# Runbook: start the mail server (work package M1)

The owner runs these steps on the Unraid host. An agent never runs them.
After these steps, Stalwart runs on private Docker networks with its data in PostgreSQL. It receives no
real mail yet: the Cloudflare Email Worker (M2), the ingest job (M3) and the relay (M4) come later.

Settings and reasons: `scout/ops/mail/stalwart/README.md`.

## 0. Before you start

Check each item:

1. Phase 0 is done (P0-08b). `dc.sh ps` shows `db` and `app` (and `worker` from phase 1).
2. The deployed release has the folder `ops/mail/stalwart/` and the new `ops/compose.yml`. Check:

   ```sh
   ls /mnt/user/appdata/scout/ops/mail/stalwart/apply-config.sh /mnt/user/appdata/scout/ops/host/mail-egress.sh
   ```

3. Docker uses the iptables firewall (the Unraid default). Check that the chain `DOCKER-USER` exists
   and that `FORWARD` jumps to it:

   ```sh
   iptables -S DOCKER-USER
   iptables -C FORWARD -j DOCKER-USER && echo ok
   ```

4. You know the two personal mail names (owner action 7 of `subsystem-mail.md`), for example `jason` and the name of your wife.

## 1. Make the networks again (one time)

The networks `mail-app`, `mail-ingest` and `mail-out` now have fixed subnets. Docker cannot change the
subnet of a network that exists. A new Docker Compose (tested with 5.7.1) makes the network again by itself
during the deploy. An older Compose can stop with a network error. So do this step one time in each case.
The app is off for about one minute.

```sh
cd /mnt/user/appdata/scout/ops
./dc.sh down          # stops db, app and worker; the data stays in the data folder
./dc.sh up -d         # makes the networks with the new subnets and starts db, app (and worker)
docker network inspect scoutv2_mail-app -f '{{range .IPAM.Config}}{{.Subnet}}{{end}}'
```

The last command must print `172.30.240.0/28`.
If Docker says that a pool overlaps, another network uses `172.30.240.0/24`. Stop and tell the lead agent.

## 2. Write mail.env

```sh
ENVD=/mnt/user/appdata/scout/env
cp -n /mnt/user/appdata/scout/ops/env/mail.env.example "$ENVD/mail.env"
chmod 600 "$ENVD/mail.env"
PW="$(openssl rand -hex 24)"
sed -i "s|^STALWART_DB_PASSWORD=.*|STALWART_DB_PASSWORD=$PW|" "$ENVD/mail.env"
unset PW
nano "$ENVD/mail.env"
```

In the editor, set `MAIL_DOMAIN=scoutguide.net`, `MAIL_OWNER_NAME` and `MAIL_WIFE_NAME`.
Keep `STALWART_RELAY_SECRET` and `MAIL_RELAY_USER` empty until M4.

Add the profile `mail` to `host.env`:

```sh
sed -i 's|^COMPOSE_PROFILES=.*|COMPOSE_PROFILES=worker,mail|' /mnt/user/appdata/scout/env/host.env
grep COMPOSE_PROFILES /mnt/user/appdata/scout/env/host.env
```

## 3. Add the firewall rules (User Scripts)

1. Open Settings, then User Scripts. Select "Add new script". Type the name `scout-mail-egress`.
2. Edit the script. Write these lines:

   ```sh
   #!/bin/bash
   /mnt/user/appdata/scout/ops/host/mail-egress.sh
   ```

3. Set the schedule to "At Startup of Array". Save.
4. Add a second entry: make a copy named `scout-mail-egress-5min`. Set its schedule to "Custom" and
   type the cron line `*/5 * * * *`. Save.
   This run refreshes the addresses of `smtp.mx.cloudflare.net`. It also repairs the rules after a boot.

The script fails closed:

- If the script runs before Docker, it makes the chain `DOCKER-USER` and the jump itself. Docker keeps them.
- If `smtp.mx.cloudflare.net` does not resolve, the script keeps the old relay addresses.
  After a boot no old address exists. Then the script closes all ports except DNS and exits with 1.
  Mail cannot go out until the next good run, at most 5 minutes later. Stalwart keeps the messages in its queue.
- A run that exits with 1 writes lines with `ERROR` in the User Scripts log. One such line after a boot is normal.
  If each run shows the line, check the DNS of the host: `getent ahostsv4 smtp.mx.cloudflare.net`.

## 4. First start (GitHub window)

The first start loads the spam rule set from GitHub. Open the GitHub window only for this step.

```sh
/mnt/user/appdata/scout/ops/host/mail-egress.sh --github-window
/mnt/user/appdata/scout/ops/mail/stalwart/apply-config.sh
/mnt/user/appdata/scout/ops/host/mail-egress.sh
```

The second command takes about one minute. Its last line must be `settings_changed=yes`.
It must also print `Spam rules of the rule set: 66` (or another number above 0).
If it prints a WARNING about the spam rule set, keep the window open and run the second command again.
The third command closes the GitHub window. Always run it.

## 5. Checks

Record each result in `docs/rebuild/phase-4-record.md` (M1 part).

1. **Idempotent.** Run the script again:

   ```sh
   /mnt/user/appdata/scout/ops/mail/stalwart/apply-config.sh | tail -1
   ```

   It must print `settings_changed=no`.

2. **Pinned image, no port.**

   ```sh
   docker inspect scoutv2-mail-1 -f '{{.Config.Image}} {{json .HostConfig.PortBindings}}'
   ```

   It must print `stalwartlabs/stalwart:v1.0.1@sha256:b9da4df8b4efc06bc926dd6e990bdeb0ad7b9261a7c3893d74b0461a00bb389b {}`.

3. **The role stalwart cannot read Scout data.**

   ```sh
   PW="$(sed -n 's/^STALWART_DB_PASSWORD=//p' /mnt/user/appdata/scout/env/mail.env)"
   docker exec -e PGPASSWORD="$PW" scoutv2-db-1 psql -X -h 127.0.0.1 -U stalwart -d scoutguide -c 'select 1'
   unset PW
   ```

   It must fail with `permission denied for database "scoutguide"`.

4. **No port 25 and no port 80 from the mail container.** Run each command. Each must fail (connection refused or reset):

   ```sh
   docker exec scoutv2-mail-1 curl -sS -m 5 telnet://smtp.gmail.com:25 </dev/null
   docker exec scoutv2-mail-1 curl -sS -m 5 http://example.com/
   docker exec scoutv2-mail-1 curl -sS -m 5 telnet://192.168.1.1:80 </dev/null
   ```

   Use the address of your router in the third command. This command must print a line with
   `Connected to smtp.mx.cloudflare.net` (the relay port is open):

   ```sh
   docker exec scoutv2-mail-1 curl -sS -m 10 -v telnet://smtp.mx.cloudflare.net:465 </dev/null 2>&1 | grep -i connected
   ```

   Repeat all four commands after a full reboot of the Unraid server (the User Scripts entry adds the rules again).
   Run the first three commands as soon as the mail container runs. They must fail immediately after the boot.
   The fourth command can fail for a maximum of 5 minutes after the boot. Then it must print the line.
   Also print the rules and the boot order. The first line of `--show` must be the jump from `DOCKER-USER`:

   ```sh
   /mnt/user/appdata/scout/ops/host/mail-egress.sh --show
   iptables -S FORWARD | head -3
   ```

   The line `-A FORWARD -j DOCKER-USER` must be there exactly one time.

5. **No access from outside.** From a phone on mobile data (Wi-Fi off), open `http://<home IP>:8080/` and
   `http://<home IP>:25/`. Neither may answer. Also check that `dc.sh ps` shows no published port for `mail`.

6. **Same addresses after restarts.**

   ```sh
   cd /mnt/user/appdata/scout/ops
   for i in 1 2; do ./dc.sh down; ./dc.sh up -d; done
   docker inspect scoutv2-mail-1 -f '{{range $k, $v := .NetworkSettings.Networks}}{{$k}}={{$v.IPAddress}} {{end}}'
   docker inspect scoutv2-app-1 -f '{{range $k, $v := .NetworkSettings.Networks}}{{$k}}={{$v.IPAddress}} {{end}}'
   ```

   The mail container must show `172.30.240.2`, `172.30.240.18` and `172.30.240.34`. The app must show `172.30.240.3`.

7. **JMAP from the app address works.** The app container does not mount the key file before M5a.
   So use a one-off container with the app address while the app is stopped for one minute:

   ```sh
   cd /mnt/user/appdata/scout/ops
   ./dc.sh stop app
   KEY="$(sed -n 's/^MAIL_JMAP_KEY_OWNER=//p' /mnt/user/appdata/scout/secrets/mail_jmap_app)"
   ACC="$(sed -n 's/^MAIL_JMAP_ACCOUNT_OWNER=//p' /mnt/user/appdata/scout/secrets/mail_jmap_app)"
   echo "{\"using\":[\"urn:ietf:params:jmap:core\",\"urn:ietf:params:jmap:mail\"],\"methodCalls\":[[\"Mailbox/get\",{\"accountId\":\"$ACC\",\"properties\":[\"name\"]},\"0\"]]}" |
     KEY="$KEY" docker run --rm -i --network scoutv2_mail-app --ip 172.30.240.3 -e KEY --entrypoint curl \
       stalwartlabs/stalwart:v1.0.1@sha256:b9da4df8b4efc06bc926dd6e990bdeb0ad7b9261a7c3893d74b0461a00bb389b \
       -sS --variable %KEY --expand-header 'Authorization: Bearer {{KEY}}' -H 'Content-Type: application/json' \
       --data-binary @- http://172.30.240.2:8080/jmap/
   unset KEY ACC
   ./dc.sh up -d app
   ```

   The answer must list the mailboxes (Inbox, Junk Mail and others).

8. **The app cannot reach the SMTP listener.**

   ```sh
   docker run --rm --network scoutv2_mail-app --entrypoint curl \
     stalwartlabs/stalwart:v1.0.1@sha256:b9da4df8b4efc06bc926dd6e990bdeb0ad7b9261a7c3893d74b0461a00bb389b \
     -sS -m 5 telnet://172.30.240.2:25 </dev/null
   ```

   It must fail with "Connection refused". The address 172.30.240.18 is not on `mail-app`, so the app cannot reach it at all.

9. **Backup and restore.** Run the backup and check the set:

   ```sh
   /mnt/user/appdata/scout/ops/backup/backup.sh --local-only
   ls /mnt/user/backups/scout/daily/ | tail -6
   ```

   The newest set must have a file `*.stalwart.pgdump.enc` and a file `*.mail-etc.tar.enc`.
   Then run the restore test. It restores the Scout dump and the mail dump into a scratch database with no network:

   ```sh
   /mnt/user/appdata/scout/ops/backup/restore-test.sh
   ```

   It must print `The dump of the database stalwart restores with no error` and `Restore test passed`.
   Run it one time each quarter (design section 8). `scout/ops/ci/mail.sh` (M-R8) runs the full restore of
   section 7 in CI on each change: restore, `apply-config.sh`, four accounts, same settings, old mail.

10. **Memory.** After 7 days, read the memory of the mail container. It must stay under 2 GiB:

    ```sh
    docker stats --no-stream scoutv2-mail-1
    ```

## 6. Later changes

- Any change to the settings: change `scout/ops/mail/stalwart/plan.ndjson.tmpl` in the repository, deploy, then run `apply-config.sh`.
- New JMAP keys for the app or the worker: delete `/mnt/user/appdata/scout/secrets/mail_jmap_app` (or `_worker`) and run `apply-config.sh`.
  Then give the new keys to the container: `import-keys` for the app (`mail-api.md`), `worker.env` for the worker (`mail-ingest.md`).
- At each run, `apply-config.sh` checks that the keys of each key file exist in Stalwart. If a key is missing
  or differs (for example after a restore of an older dump), the script makes new keys, prints a WARNING and
  prints `settings_changed=yes`. Then give the new keys to the app and the worker, as in the line above.
- Logs: `./dc.sh logs --tail 100 mail`.
- Stalwart upgrade: see "Versions" in the README. Make a backup first: `backup.sh --predeploy`.

## 7. Restore the mail database

Do this only if the database `stalwart` is lost or damaged. The database holds all mail.
Mail is off during these steps. Inbound mail waits in R2 and arrives after the restore.
Mail that arrived after the backup is not in the dump. The Email Worker stored each raw message in R2
(`mail-ingest.md`). No replay procedure exists yet. Tell the lead agent if you need these messages.
In each command, `<su>` is the superuser name of `host.env` (`scout` after the cutover).

1. Find the set. Use the newest set that has a mail dump:

   ```sh
   ls -1 /mnt/user/backups/scout/daily/ | grep stalwart | tail -3
   set=/mnt/user/backups/scout/daily/scout-<stamp>
   PASS=/mnt/user/appdata/scout/secrets/backup_passphrase
   ```

   If the server is new, do section 1 and section 3 first. Restore `env/` from the set (step 6 shows the command).

2. Stop the mail service:

   ```sh
   cd /mnt/user/appdata/scout/ops
   ./dc.sh rm -s -f mail
   ```

3. Keep the current database under a new name, if it exists:

   ```sh
   docker exec scoutv2-db-1 psql -U <su> -d postgres -c "ALTER DATABASE stalwart RENAME TO stalwart_before_restore"
   ```

4. Make the role and an empty database `stalwart`. Do not run `apply-config.sh` now: it starts Stalwart, and
   Stalwart writes new tables into the empty database.

   ```sh
   PW="$(sed -n 's/^STALWART_DB_PASSWORD=//p' /mnt/user/appdata/scout/env/mail.env)"
   { printf '\\set stalwart_password %s\n\\set scout_db scoutguide\n' "$PW"; cat /mnt/user/appdata/scout/ops/db/init/20-stalwart.sql; } |
     docker exec -i scoutv2-db-1 psql -X -q -v ON_ERROR_STOP=1 -U <su> -d postgres
   unset PW
   ```

5. Restore the dump. The plain dump goes through a pipe only. The command must end with no error line:

   ```sh
   openssl enc -d -aes-256-cbc -pbkdf2 -iter 600000 -md sha256 -pass "file:$PASS" -in "$set.stalwart.pgdump.enc" |
     docker exec -i scoutv2-db-1 pg_restore -U <su> -d stalwart --no-owner --role=stalwart --exit-on-error
   ```

6. Restore the config folder of Stalwart and the JMAP key files of the same set:

   ```sh
   openssl enc -d -aes-256-cbc -pbkdf2 -iter 600000 -md sha256 -pass "file:$PASS" -in "$set.mail-etc.tar.enc" |
     tar -C /mnt/user/appdata/scout/mail -xf -
   openssl enc -d -aes-256-cbc -pbkdf2 -iter 600000 -md sha256 -pass "file:$PASS" -in "$set.config.tar.enc" |
     tar -C /mnt/user/appdata/scout -xf - secrets/mail_jmap_app secrets/mail_jmap_worker
   ```

   To restore `env/` on a new server, use the second command with `env` in place of the two file names.

7. Apply the settings and start the mail service:

   ```sh
   /mnt/user/appdata/scout/ops/mail/stalwart/apply-config.sh | tail -1
   ```

   It must print `settings_changed=no`. The GitHub window is not necessary, because the dump holds the spam rules.
   If it prints `settings_changed=yes`, run it again without `| tail -1` and read the log lines.
   The line `Make new JMAP API keys` means that a key file did not agree with the dump. The script made new keys.

8. Only if step 7 made new keys (a line with `WARNING: the app has old keys` or `the worker has old keys`):
   give the new keys to the app and to the worker.

   - App: run `import-keys` again (`mail-api.md`).
   - Worker: write the `MAIL_JMAP_` lines of `secrets/mail_jmap_worker` into `worker.env` (`mail-ingest.md`).
     Then start the worker again: `/mnt/user/appdata/scout/ops/dc.sh up -d --force-recreate worker`.

9. Check: open the Scout Inbox on a phone. The old mail must be there. Send one test message in each direction.
10. After 7 days with no problem, remove the old database:

    ```sh
    docker exec scoutv2-db-1 psql -U <su> -d postgres -c "DROP DATABASE stalwart_before_restore"
    ```

## 8. Undo

```sh
cd /mnt/user/appdata/scout/ops
sed -i 's|^COMPOSE_PROFILES=.*|COMPOSE_PROFILES=worker|' /mnt/user/appdata/scout/env/host.env
./dc.sh rm -s -f mail
/mnt/user/appdata/scout/ops/host/mail-egress.sh --remove
```

The database `stalwart` stays. Remove it only after a backup: `docker exec scoutv2-db-1 psql -U scout -c 'DROP DATABASE stalwart'`.
