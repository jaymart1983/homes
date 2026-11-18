# Runbook: remove the Stalwart mail server and the inbound mail path (AIR-PLAN S1)

The owner removed Mail on 2026-11-17 (`docs/rebuild/AIR-PLAN.md`, stream S1, decision D4).
This runbook removes each part of the old mail stack. The coordinator does the steps. Build agents do not.

Keep these parts:

- The Cloudflare **Email Sending** domain and its DNS records (SPF, DKIM, DMARC for sending).
  The new notification email (AIR-PLAN S4) uses it.
- The value `mail` of the column `ops.outbox.channel`. S4 uses it.

Status at the start (coordinator, 2026-11-17): the container is stopped. A dump of the database `stalwart` exists.

## 0. Before you start

1. Make sure that the dump of the database `stalwart` is in a safe place and opens with `pg_restore --list`.
2. Make a full Scout backup: `/mnt/user/appdata/scout/ops/backup/backup.sh`. Migration 1200 drops tables with no export.
3. Do steps 1 to 3 **before** you deploy the release with migration 1200. That release has no `mail-egress.sh`
   and no Stalwart files in `/mnt/user/appdata/scout/ops/`.

## 1. Remove the host firewall rules of the mail container

1. Open Unraid **Settings > User Scripts**. Delete the entry `scout-mail-egress`.
2. As root, remove the rules with the script of the current release:

   ```
   /mnt/user/appdata/scout/ops/host/mail-egress.sh --remove
   /mnt/user/appdata/scout/ops/host/mail-egress.sh --show
   ```

   `--show` must print nothing.
3. If the script is not there any more, remove the chains by hand:

   ```
   for t in iptables ip6tables; do
     for p in DOCKER-USER FORWARD INPUT; do
       $t -w -S "$p" 2>/dev/null | grep -E -- '-j SCOUT-MAIL-(OUT|IN)$' | sed 's/^-A/-D/' |
         while read -r rule; do $t -w $rule; done
     done
     for c in SCOUT-MAIL-OUT SCOUT-MAIL-IN; do $t -w -F "$c" 2>/dev/null; $t -w -X "$c" 2>/dev/null; done
   done
   iptables -w -S | grep -c SCOUT-MAIL   # must print 0
   ```

## 2. Remove the container, the profile and the networks

1. Remove the profile `mail` from `host.env`:

   ```
   sed -i 's|^COMPOSE_PROFILES=.*|COMPOSE_PROFILES=worker|' /mnt/user/appdata/scout/env/host.env
   grep COMPOSE_PROFILES /mnt/user/appdata/scout/env/host.env
   ```

2. Remove the stopped container. The compose project is `scoutv2`:

   ```
   docker ps -a --filter label=com.docker.compose.project=scoutv2 --filter label=com.docker.compose.service=mail -q |
     xargs -r docker rm -f -v
   ```

3. Remove the three mail networks. Docker refuses to remove a network that a container still uses.
   Then step 2 or the next deploy is not done yet.

   ```
   docker network rm scoutv2_mail-app scoutv2_mail-ingest scoutv2_mail-out
   docker network ls | grep -E 'mail' || echo "No mail network."
   ```

4. Remove the Stalwart image: `docker image ls stalwartlabs/stalwart -q | xargs -r docker image rm`.

## 3. Remove the files on the server

1. Remove the env file of the mail container: `rm -f /mnt/user/appdata/scout/env/mail.env`.
2. Remove the JMAP key files: `rm -f /mnt/user/appdata/scout/secrets/mail_jmap_app /mnt/user/appdata/scout/secrets/mail_jmap_worker`.
3. Remove the `MAIL_JMAP_*`, `SCOUT_MAIL_*` lines from `worker.env`, and `SCOUT_CONTENT_ORIGIN` from `app.env`.
   The new templates (`scout/ops/env/*.env.example`) do not list them.
4. Remove `SCOUT_MAIL_DIR` from `host.env`.
5. Remove the appdata folder of Stalwart: `rm -rf /mnt/user/appdata/scout/mail`.

## 4. Drop the database and the role `stalwart`

Run as the superuser of the cluster (`SCOUT_DB_SUPERUSER` in `host.env`, `scout` after the cutover):

```
cd /mnt/user/appdata/scout/ops
./dc.sh exec -T db psql -U scout -d postgres -v ON_ERROR_STOP=1 \
  -c "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = 'stalwart'" \
  -c "DROP DATABASE IF EXISTS stalwart" \
  -c "DROP ROLE IF EXISTS stalwart"
./dc.sh exec -T db psql -U scout -d postgres -Atc "SELECT count(*) FROM pg_database WHERE datname = 'stalwart'"
```

The last command must print `0`. The Scout database keeps its CONNECT grants. The step changes nothing in it.

## 5. Deploy the release with migration 1200

1. Deploy as usual (`scout/ops/runbooks/deploy.md`). The migrate step applies `1200_purge_plan_mail_compare.sql`
   and `1219_repair_parcel_point_hold_kind.sql`.
2. Make the empty file secret `cf_email_token` if `deploy.sh` did not make it:
   `install -m 400 -o 10001 -g 10001 /dev/null /mnt/user/appdata/scout/secrets/cf_email_token`.
   S4 gives the token value later.
3. Check that the stack has no mail service: `./dc.sh config --services` prints `db`, `app`, `migrate` and `worker` only.

## 6. Cloudflare: remove the inbound mail path

Use the Cloudflare dashboard or the API token of the lead session. Do not remove the Email Sending domain.

1. **Email > Email Routing > Routing rules** for `scoutguide.net`:
   - Set the catch-all rule to **Drop**, or turn it off. It sends to the Worker `scout-mail-edge` now.
   - Delete each custom address rule that sends to `scout-mail-edge` (for example `dmarc@` and `mailtest@`).
   - If no other rule is left, turn off Email Routing. Then remove the Email Routing MX and TXT records that
     Cloudflare added. Keep the DNS records of Email Sending.
2. **Workers & Pages**: delete the Worker `scout-mail-edge`. Its secrets (`VALID_ADDRESSES`, `BACKUP_ADDRESS`) go with it.
3. **R2**: empty and delete the bucket `scout-mail-inbound`. Delete the R2 API token for this bucket
   (the token of `SCOUT_MAIL_R2_ACCESS_KEY_ID`).
4. **Email Routing > Destination addresses**: delete the backup address of `scout-mail-edge` if no other rule uses it.
5. Photo Worker `scout-img-proxy`: the new release has no `/m/` route. Deploy it again from
   `scout/ops/cloudflare/img-proxy/` with `scout/ops/runbooks/img-proxy.md`. Delete its secret for mail images
   if one exists.

## 7. Credentials

Remove these items from the password manager when they exist: the Stalwart admin password, the
`STALWART_DB_PASSWORD`, the JMAP keys, the R2 token of `scout-mail-inbound`, and the SMTP token of the Stalwart relay
(`smtp.mx.cloudflare.net`). Keep the Cloudflare API token that S4 uses for Email Sending.

## 8. Checks

- `iptables -w -S | grep -c SCOUT-MAIL` prints `0`.
- `docker ps -a | grep -ci stalwart` prints `0`.
- The database `stalwart` and the role `stalwart` do not exist.
- `SELECT to_regclass('ops.mail_accounts'), to_regclass('core.chat_thread'), to_regclass('core.market_stat')`
  returns three nulls.
- A test message to an old Scout address is not delivered to R2 (the bucket does not exist).
