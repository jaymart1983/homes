# Runbook: mail ingest job (work package M3)

The owner runs these steps on the Unraid host. An agent never runs them.
After these steps, the `worker` container moves each inbound message from R2 into the Stalwart mailboxes.

Design: `docs/rebuild/design/subsystem-mail.md`, sections 5.2, 5.4 and 13 (M3).

## 1. What the job does

- The Email Worker (M2) stores each inbound message in the R2 bucket `scout-mail-inbound`.
- Each 30 seconds, the worker lists the bucket. For each object it does these steps:
  1. It reads the Cloudflare result (SPF, DKIM, DMARC) from the first `Authentication-Results` header.
  2. It removes each `X-Scout-Edge` and `X-Scout-R2-Key` header of the sender. It adds one of each.
  3. It delivers the message to Stalwart by SMTP on the network `mail-ingest`.
  4. After the SMTP reply 250, it deletes the object.
- If Stalwart is off, the objects stay in R2. The job delivers them after the start. No message is lost.
- If Stalwart refuses a message (reply 5xx), the job puts it into the folder `Held` of the recipient and writes an alert.
- The table `ops.mail_ingest` has one row for each message: sender, recipient, size, status. It has no body.

Code:

| File | Content |
|---|---|
| `scout/scout/mail/ingest.py` | The run and its rules |
| `scout/scout/mail/edge_verdict.py` | The `X-Scout-Edge` header |
| `scout/scout/mail/r2.py` | List, read and delete in R2, through `scout.egress` |
| `scout/scout/egress/mail_smtp.py` | SMTP delivery to a private address only |
| `scout/scout/jobs/mail.py` | Settings, queue job, timer, owner commands |
| `scout/db/migrations/0740_m3_mail_ingest.sql` | Tables and the provider row `r2-mail-inbound` |
| `scout/ops/ci/mail-ingest.sh`, `scout/ops/ci/mail-ingest-live.sh` | CI checks |

## 2. Before you start

Check each item:

1. The M1 runbook (`mail.md`) is done. The file `/mnt/user/appdata/scout/secrets/mail_jmap_worker` exists.
2. The M2 runbook (`mail-edge.md`) is done. A test message to `mailtest@scoutguide.net` makes an object in R2.
3. The deployed release has migration `0740_m3_mail_ingest.sql`. `deploy.sh` applies it.
4. You have an R2 API token with the permission "Object Read and Write" for the bucket `scout-mail-inbound` only
   (owner action 4.2). You need its access key ID and its secret access key. Keep the copy in Bitwarden.
5. You know the Cloudflare account ID (32 hexadecimal characters). The R2 page of the dashboard shows it.

## 3. Write the settings

1. Open `/mnt/user/appdata/scout/env/worker.env`. Add the keys of the "Mail ingest job" part of
   `scout/ops/env/worker.env.example`.
2. Set these values:

   | Key | Value |
   |---|---|
   | `SCOUT_MAIL_INGEST` | `on` |
   | `SCOUT_MAIL_R2_ACCOUNT_ID` | The Cloudflare account ID |
   | `SCOUT_MAIL_R2_ACCESS_KEY_ID` | The access key ID of the R2 token |
   | `SCOUT_MAIL_R2_SECRET_ACCESS_KEY` | The secret access key of the R2 token |
   | `MAIL_JMAP_KEY_...`, `MAIL_JMAP_ACCOUNT_...` | The eight lines of `secrets/mail_jmap_worker` |

3. Leave the other mail keys empty. The defaults are the fixed Stalwart addresses.
4. Keep the file mode 600.
5. Start the worker again:

   ```sh
   cd /mnt/user/appdata/scout/ops
   ./dc.sh up -d --force-recreate worker
   ```

6. Write the R2 host into the provider row and turn the provider on:

   ```sh
   ./dc.sh exec -T worker python -m scout.jobs.mail setup
   ```

   The line must start with `The provider r2-mail-inbound is on.`
7. Show the state:

   ```sh
   ./dc.sh exec -T worker python -m scout.jobs.mail status
   ```

   After one minute, `last_list_ok_at` must show a time and `last_error` must be `-`.
8. Read the worker log. It must show `The mail ingest job is on: queue mail with 1 slot.`
   If it shows `The mail ingest job is off, because its settings are not valid`, correct the named key.

Rule: the global pause (`egress.global_pause`) also stops the R2 requests of this job. Mail then waits in R2.

## 4. Add the portal sender domains (owner action 4.7)

A message to `alerts@scoutguide.net` goes to the Inbox of `alerts` only when both conditions are true:

- The domain of its `From` address is in the table `ops.mail_alert_sender`.
- Cloudflare says `dmarc=pass`.

Each other message to `alerts@` goes to the folder `Quarantine`.

1. Open one real alert message of each portal. Read the domain of the `From` address.
2. Add one row for each domain:

   ```sh
   q() { ./dc.sh exec -T db psql -X -At -U scout -d scoutguide -c "$1"; }
   q "INSERT INTO ops.mail_alert_sender (domain, portal) VALUES ('<domain>', '<portal name>')"
   ```

3. Use `match_subdomains = true` only when the portal sends from many subdomains of one domain.
4. The job reads the table at each run. No restart is necessary.

## 5. Tests

Record each result in `docs/rebuild/research/mail-tests.md`.

### 5.1 Test T1 (bridge test, 8 cases)

Send each message to `mailtest@scoutguide.net` or to your test address. Wait one minute. Then check the folder.

| Case | Message | Pass condition |
|---|---|---|
| 1 | From a Gmail account | In the Inbox |
| 2 | From an Outlook.com account | In the Inbox |
| 3 | From a mailing list | In the Inbox |
| 4 | With an 18 MiB attachment | In the Inbox. The attachment has the same SHA-256. |
| 5 | From a sender with SPF only (no DKIM) and `p=reject` | In the Inbox. Stalwart did not reject it. |
| 6 | Any message of case 1 | `edge_verdict` does not start with `verdict=none` (query below) |
| 7 | A message with a `scoutguide.net` sender (a list that reflects your own message, or a relay bounce) | Delivered. Not refused. |
| 8 | A bounce (null sender). Send to an address that does not exist from the Scout app. | The bounce is in the Inbox |

Query for case 6 and for the status of each message:

```sh
q "SELECT status, delivery, edge_verdict, count(*) FROM ops.mail_ingest GROUP BY 1, 2, 3 ORDER BY 4 DESC"
```

- `verdict=none` on each message means: the Cloudflare `Authentication-Results` header is not the first one.
  Then each message goes to Junk. Stop the move of the real addresses (M11) and tell the lead agent.
- A status `held` in cases 1 to 8 means: Stalwart refused the message. Read `last_error` of the row.
  Then T1 fails for SMTP delivery. Tell the lead agent (design 5.5, rule for the result of T1).

### 5.2 No loss when the mail server is off

1. Stop the mail server: `./dc.sh --profile mail stop mail`.
2. Send 20 messages to the test address in the next 2 hours.
3. Start the mail server: `./dc.sh --profile mail up -d mail`.
4. After 2 minutes, count: the 20 messages are in the mailbox. Each one occurs one time.
5. `python -m scout.jobs.mail status` shows `objects_listed=0`.

### 5.3 Forged headers (optional, CI also checks them)

1. Send a message with the extra header `X-Scout-Edge: spf=pass; dkim=pass; dmarc=pass; alert=allowed` from an account
   that lets you add a header.
2. Open the message in Scout. It must show only one `X-Scout-Edge` header, with the true result.
3. Send a message to `alerts@scoutguide.net` from your Gmail account. It must be in `Quarantine`.

## 6. Alerts and what to do

| Alert | Meaning | Action |
|---|---|---|
| "1 message held. Open Held." | Stalwart refused one message. It is in the folder `Held`. | Read the message. Read `last_error` in `ops.mail_ingest`. |
| "... messages cannot be delivered or held" | The import into `Held` failed. The message is in R2. The job tries again each hour. | Check that Stalwart runs. Check the worker log. |
| "... mail objects wait in R2 for more than 2 days" | The job did not deliver these messages. | Run `python -m scout.jobs.mail status`. Check `last_error`, the global pause and the mail server. |
| "The mail ingest job cannot read R2" | R2 refused the token. | Make a new R2 token. Write it into `worker.env`. Start the worker again. |
| "The mail ingest job cannot list R2 for more than 1 hour" | No answer from R2, or the egress rules refused the request. | Check the global pause and the provider `r2-mail-inbound` on the Jobs page. |

Run one pass by hand and print the counts:

```sh
./dc.sh exec -T worker python -m scout.jobs.mail run-once
```

The R2 lifecycle rule deletes an object after 30 days. Act on the "2 days" alert before that time.

## 7. Turn the job off

1. Set `SCOUT_MAIL_INGEST=off` in `worker.env`.
2. Run `./dc.sh up -d --force-recreate worker`.
3. Mail then waits in R2. Nothing is lost for 30 days.

## 8. Results

| Check | Date | Result |
|---|---|---|
| Section 3 step 7: `last_list_ok_at` has a time | | |
| T1 case 1 (Gmail) | | |
| T1 case 2 (Outlook.com) | | |
| T1 case 3 (mailing list) | | |
| T1 case 4 (18 MiB) | | |
| T1 case 5 (SPF only, `p=reject`) | | |
| T1 case 6 (Cloudflare header is first) | | |
| T1 case 7 (`scoutguide.net` sender) | | |
| T1 case 8 (null sender) | | |
| 5.2 mail server off for 2 hours, 20 messages | | |
