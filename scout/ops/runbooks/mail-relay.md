# Runbook: outbound relay and bounce path (work package M4)

The owner does each step in this runbook. An agent does not hold the Cloudflare token, does not change the
Cloudflare account and does not run a command on the Unraid server.

The relay is Cloudflare Email Sending (owner decision, plan section 11). Stalwart sends each message for a
remote address to `smtp.mx.cloudflare.net:465` with implicit TLS. Mail between Scout accounts stays inside Stalwart.
The home server never sends to port 25. The `mail-out` firewall rules (`scout/ops/host/mail-egress.sh`) drop port 25.

All addresses in this runbook are the production addresses of `scoutguide.net`.

## 1. What is ready in the repository

| File | Content |
|---|---|
| `scout/ops/mail/stalwart/plan.ndjson.tmpl` | Route `smarthost`: `smtp.mx.cloudflare.net:465`, implicit TLS, certificate checks on, user `api_token`, token from the environment variable `STALWART_RELAY_SECRET` |
| `scout/ops/mail/stalwart/apply-config.sh` | Sets the relay credentials when `STALWART_RELAY_SECRET` in `mail.env` has a value |
| `scout/ops/mail/stalwart/README.md` | Section "Outbound relay (M4)": each relay setting and its reason |
| `scout/ops/mail/relay/send-test.sh` | Sends one message through Stalwart with JMAP, as the Scout app does |
| `scout/ops/mail/relay/t4-check.py` | Reads one saved raw message and checks the T4 rules |
| `scout/ops/mail/relay/direct-route-test.sh` | Sets direct delivery on purpose and proves that no packet leaves the host on port 25 |
| `scout/contracts/mail-relay.json` | Relay limits and the compose limits of M7a and M7b |
| `scout/ops/ci/mail.sh --relay` | CI checks M4-S1 to M4-S3 and M4-R1 to M4-R8 with a mock relay |

## 2. Before you start

Check each item:

1. M1 is done. `./dc.sh ps` shows `mail` as healthy.
2. Owner action 4.3 is done: the account has Workers Paid (about 5 USD each month).
3. Owner action 4.4 is done: `scoutguide.net` is onboarded in Cloudflare Email Sending. Add the records that the
   dashboard shows. They are on the subdomain `cf-bounce` (MX, SPF TXT and the DKIM key `cf-bounce._domainkey`).
4. The zone has the DMARC record `_dmarc` TXT `v=DMARC1; p=none; rua=mailto:dmarc@scoutguide.net` (plan 11.4 step 6).
5. The zone has no record with the home IP address and no relay link-tracking record. Check in the DNS page of
   `scoutguide.net`. Record the result (check M4-6 in section 11).
6. In the Email Sending settings of `scoutguide.net`, "Drop suppressed recipients" is off (the default).
   Then a suppressed recipient makes Cloudflare refuse the message, and Stalwart puts a bounce into your Inbox.

## 3. Make the relay token

1. In the Cloudflare dashboard, open "My Profile", then "API Tokens". Select "Create Token", then "Custom token".
2. Name: `scout-mail-relay`.
3. Permissions: Account, "Email Sending", Edit. The exact permission name can differ in the dashboard. Select the
   permission that allows send. Give no other permission.
4. Account resources: your account only.
5. Create the token. Copy it one time into Bitwarden (item "Scout mail relay token"). Do not put it in chat.

## 4. Put the token in mail.env

Run on the Unraid host. The command reads the token with no echo, so it is not in the shell history.

```sh
ENVF=/mnt/user/appdata/scout/env/mail.env
read -rs -p "Relay token: " T; echo
sed -i "s|^STALWART_RELAY_SECRET=.*|STALWART_RELAY_SECRET=$T|" "$ENVF"
unset T
sed -i 's|^MAIL_RELAY_USER=.*|MAIL_RELAY_USER=|' "$ENVF"
grep -c '^STALWART_RELAY_SECRET=.\{20,\}$' "$ENVF"
```

The last command must print `1`. Keep `MAIL_RELAY_USER` empty. `apply-config.sh` sets the user `api_token`.

Apply the settings:

```sh
/mnt/user/appdata/scout/ops/mail/stalwart/apply-config.sh | tail -1
/mnt/user/appdata/scout/ops/mail/stalwart/apply-config.sh | tail -1
```

The first command must print `settings_changed=yes`. The second must print `settings_changed=no`.
If the script stops with "must be a Cloudflare API token", the token has a space or a quote. Do step 4 again.

## 5. T5: port test

```sh
docker exec scoutv2-mail-1 curl -sS -m 15 -v smtps://smtp.mx.cloudflare.net:465 2>&1 |
  grep -E 'SSL connection using|subject:|issuer:|< 220'
```

Pass: the output has a line `SSL connection using TLSv1.3` (or TLSv1.2), a certificate subject for
`smtp.mx.cloudflare.net` or `*.mx.cloudflare.net`, and a line that starts with `< 220`.
Cloudflare documents port 465 only. The firewall allows only 465. Record port 587 as "not offered".

## 6. T4: header test with Gmail, Outlook.com and iCloud

1. Find the home address. On a phone on the home Wi-Fi, open `https://1.1.1.1/cdn-cgi/trace`. Write down the `ip=`
   value. If the home connection has IPv6, also write down the first four groups of the IPv6 address (the /64 prefix).
2. Send one message to each of your test mailboxes. The app container must stop for one minute,
   because `send-test.sh` uses the app address:

   ```sh
   cd /mnt/user/appdata/scout/ops
   ./dc.sh stop app
   for to in YOU@gmail.com YOU@outlook.com YOU@icloud.com; do
     ./mail/relay/send-test.sh --to "$to" --subject "Scout T4 $(date -u +%H%M)"
   done
   ./dc.sh up -d app
   ```

   Each run must print one line `sent subject=... email=... submission=...`.
3. Save the raw message of each mailbox as a file on your Mac:
   - Gmail on the web: open the message, menu "Show original", then "Download original". Gmail also shows SPF, DKIM
     and DMARC on that page.
   - Outlook.com on the web: open the message, menu "View", then "View message source". Copy all text into `outlook.eml`.
   - iCloud: open the message in Mail on the Mac. Menu "View", "Message", "Raw Source". Save it as `icloud.eml`.
4. Run the check for each file on your Mac, in the repository folder:

   ```sh
   python3 -I scout/ops/mail/relay/t4-check.py gmail.eml --home-ip HOME_IPV4 --home-ip HOME_IPV6_PREFIX::/64
   ```

   Leave out the second `--home-ip` if the home connection has no IPv6. The script never prints the home address.
5. Pass: each file gives `T4 result: PASS`. That means: no `Received` header has the home address, DKIM passes with
   `d=scoutguide.net`, and DMARC passes for `header.from=scoutguide.net`.

If a `Received` header has the home address (plan section 11, test T4):

1. Stop. Do not send more mail to outside addresses.
2. Tell the lead agent which header (the script gives the number from the top). The next step is a Stalwart setting
   that omits its own `Received` header for submitted mail. Then repeat T4.
3. If the home address still shows, the owner decides: accept it, or send through a Worker with the `send_email`
   binding (a design change).

## 7. Direct-delivery check (port 25 stays closed)

This check sets the remote route to direct MX delivery on purpose. Then it sends one message to your Gmail address
and captures TCP port 25 on the `mail-out` bridge and on the uplink interface of the host.

```sh
/mnt/user/appdata/scout/ops/mail/relay/direct-route-test.sh --to YOU@gmail.com --seconds 90
```

- `result=PASS`: Stalwart tried port 25 (`port25_bridge` above 0) and no packet left the host (`port25_uplink=0`).
- `result=INCONCLUSIVE` (exit code 2): Stalwart did not try port 25 in the wait time. Run it again with `--seconds 300`.
- `result=FAIL` (exit code 1): a packet left the host on port 25. Run `/mnt/user/appdata/scout/ops/host/mail-egress.sh`
  at once and tell the lead agent.
- `result=RESTORE-FAILED` (exit code 3): `apply-config.sh` failed at the end. The mail service can be stopped, or the
  remote route can still be `direct-test`. Run `/mnt/user/appdata/scout/ops/mail/stalwart/apply-config.sh` again now.
  The packet numbers in the line are still valid. Repeat the check after the repair.
- Exit code 1 with an `ERROR:` line and no `result=` line: the script stopped. This is not a proof. For example, a
  capture container did not run. Read the error, then run the script again.

The script stops with an error if one of its two captures does not run. Thus `port25_uplink=0` always comes from a
capture that ran.

The script always sets the relay route back and runs `apply-config.sh` at the end. Its last log line must be
`settings_changed=yes` or `settings_changed=no`. The test message can arrive later through the relay. This is correct.

## 8. Bounce check

1. Make an address that does not exist, for example `scout-bounce-` plus 12 random characters:

   ```sh
   echo "scout-bounce-$(openssl rand -hex 6)@gmail.com"
   ```

2. Send one message to it with `send-test.sh` (as in section 6, step 2). Write down the time.
3. Wait up to 15 minutes. Then read the ten newest messages of your account:

   ```sh
   cd /mnt/user/appdata/scout/ops
   ./dc.sh stop app
   KEY="$(sed -n 's/^MAIL_JMAP_KEY_OWNER=//p' /mnt/user/appdata/scout/secrets/mail_jmap_app)"
   ACC="$(sed -n 's/^MAIL_JMAP_ACCOUNT_OWNER=//p' /mnt/user/appdata/scout/secrets/mail_jmap_app)"
   IMG="$(grep -oE 'stalwartlabs/stalwart:v[0-9.]+@sha256:[0-9a-f]{64}' mail/stalwart/apply-config.sh | head -1)"
   echo "{\"using\":[\"urn:ietf:params:jmap:core\",\"urn:ietf:params:jmap:mail\"],\"methodCalls\":[
     [\"Mailbox/get\",{\"accountId\":\"$ACC\",\"properties\":[\"role\"]},\"0\"],
     [\"Email/query\",{\"accountId\":\"$ACC\",\"sort\":[{\"property\":\"receivedAt\",\"isAscending\":false}],\"limit\":10},\"1\"],
     [\"Email/get\",{\"accountId\":\"$ACC\",\"#ids\":{\"resultOf\":\"1\",\"name\":\"Email/query\",\"path\":\"/ids\"},
       \"properties\":[\"subject\",\"from\",\"receivedAt\",\"mailboxIds\"]},\"2\"]]}" |
     KEY="$KEY" docker run --rm -i --network scoutv2_mail-app --ip 172.30.240.3 -e KEY --entrypoint curl "$IMG" \
       -sS --variable %KEY --expand-header 'Authorization: Bearer {{KEY}}' -H 'Content-Type: application/json' \
       --data-binary @- http://172.30.240.2:8080/jmap/
   unset KEY ACC IMG
   ./dc.sh up -d app
   ```

   The `Mailbox/get` part gives the id of the mailbox with `"role":"inbox"`. Find the bounce in the `Email/get`
   part. Its `mailboxIds` must have the Inbox id.
   After M5b, read the Inbox in the Scout app instead.
4. Pass: a bounce message is in the Inbox within 15 minutes of the send. The subject is like "Undelivered Mail
   Returned to Sender" or "Delivery Status Notification (Failure)". Record the sender and the minutes.
5. If no bounce arrives in 15 minutes:
   - Open the Email Sending activity log of `scoutguide.net` in the dashboard. Record the status of the message
     (for example delivered, bounced, rejected).
   - Tell the lead agent. M7a then builds the relay-event path (`scout/scout/mail/relay_events.py`). The M4 bounce
     check passes only after that path works.

Cloudflare documents a bounce notice to the sender for a hard bounce. This is not verified for mail that arrives
by SMTP. This check decides it.

## 9. Suppression list and tracking

1. Open the suppression list of `scoutguide.net` in Email Sending (dashboard). The menu name can be "Suppressions".
2. Record each entry in the results table: address, reason, expiry. The bounce address of section 8 is on the list
   with no expiry. This is correct.
3. Remove each entry that is a wanted address (yours, your wife's, family). An entry marked read-only cannot be removed.
4. Tracking: Cloudflare Email Sending documents no open tracking and no click tracking (docs read on 2026-11-15).
   Check that the domain settings show no tracking option that is on. Check that the zone has no tracking record.

## 10. Size limit

The relay limit is 25 MiB for each message and 50 recipients (`scout/contracts/mail-relay.json`, Cloudflare docs
read on 2026-11-14). The compose limits are below them: 24 MiB for the full message and 17 MiB for the sum of the
attachments. CI test `tests/mailrelay/test_relay_contract.py` checks the margins. No owner step.

## 11. Results

Record each result in `docs/rebuild/research/mail-tests.md` (section M4, T4 and T5). Use this table:

| Check | Result | Date | Note |
|---|---|---|---|
| M4-1 apply-config.sh with the token: `yes`, then `no` | | | |
| M4-2 T5: port 465 with TLS and a 220 greeting | | | Port 587: not offered |
| M4-3 T4 Gmail: `T4 result` | | | |
| M4-4 T4 Outlook.com: `T4 result` | | | |
| M4-5 T4 iCloud: `T4 result` | | | |
| M4-6 Zone: no home address, no tracking record | | | |
| M4-7 Direct-delivery check: `result=` | | | `port25_bridge` and `port25_uplink` values |
| M4-8 Bounce in the Inbox within 15 minutes | | | Minutes, or "none: relay-event path needed" |
| M4-9 Suppression list read, wanted addresses removed | | | Entries |
| M4-10 No open or click tracking | | | |

## 12. Undo

1. Set `STALWART_RELAY_SECRET=` (empty) in `mail.env`. Run `apply-config.sh`. Stalwart then sends no credentials,
   and mail for outside addresses stays in the queue.
2. Delete the token `scout-mail-relay` in the Cloudflare dashboard.
