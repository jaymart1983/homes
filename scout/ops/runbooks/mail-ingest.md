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
| `scout/db/migrations/0741_m3_mail_ingest_stall.sql` | The column `list_fail_since` for the "stalled" alert |
| `scout/ops/ci/mail-ingest.sh`, `scout/ops/ci/mail-ingest-live.sh` | CI checks |

## 2. Before you start

Check each item:

1. The M1 runbook (`mail.md`) is done. The file `/mnt/user/appdata/scout/secrets/mail_jmap_worker` exists.
2. The M2 runbook (`mail-edge.md`) is done. A test message to `mailtest@scoutguide.net` makes an object in R2.
3. The deployed release has the migrations `0740_m3_mail_ingest.sql` and `0741_m3_mail_ingest_stall.sql`.
   `deploy.sh` applies them.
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

Rule: use only the test address `mailtest@scoutguide.net` until T1 case 6 and case 6b pass (section 5.1).
Do not move a real address to this mail path (M11) before that time.
The trust rule for the Cloudflare header is not proven before these two cases pass.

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
| 6b | A message with a forged `Authentication-Results` header (section 5.4) | `edge_verdict` shows the true result. The header of Cloudflare is above the forged header. |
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

### 5.4 Test T1 case 6b: prove the trust rule for the Cloudflare header

The job trusts the first `Authentication-Results` header when its service name is `mx.cloudflare.net`.
This rule is safe only when Cloudflare writes its header above each header of the sender, on each message.
If Cloudflare does not do that, a sender can write the header and get `dmarc=pass` for a portal domain.

1. Send one message to `mailtest@scoutguide.net` from an account that lets you add a header
   (for example a command-line client with your own SMTP account). Add this header:

   ```text
   Authentication-Results: mx.cloudflare.net; dkim=pass; spf=pass; dmarc=pass header.from=scout-forged.example
   ```

2. Stop the worker before you send, so that the object stays in R2: `./dc.sh stop worker`.
3. Open the Cloudflare dashboard: R2, bucket `scout-mail-inbound`, the new object. Download it.
4. Start the worker again: `./dc.sh up -d worker`.
5. Open the downloaded file in a text editor. Read the lines up to the first empty line (the header block).
6. Pass conditions:
   - An `Authentication-Results: mx.cloudflare.net; ...` header of Cloudflare is in the block.
   - It is above the forged header with `scout-forged.example`.
   - The query of section 5.1 shows an `edge_verdict` for this message that is not `dmarc=pass` from the forged line.
     Compare it with the header of Cloudflare.
7. Save the header block as `scout/tests/mail/samples/cloudflare-edge-headers.eml`:
   - Keep each header name, the order and the line breaks.
   - Replace each personal mail address, name, IP address and signature value (`b=`, `bh=`) with an example value.
   - End the file with one empty line.
8. Do steps 2 to 5 again for the message of case 1 (no forged header). Write down if the same headers of Cloudflare
   are there. Cloudflare must add its header to each message, not only to some.
9. Give the file and the result to the lead agent. The test `test_real_cloudflare_header_block` then runs in CI.
10. Record the result in `docs/rebuild/research/mail-tests.md`, section M3.

Fail: the header of Cloudflare is missing in one of the two objects, or it is below the forged header.
Then keep `SCOUT_MAIL_INGEST=off` for real addresses and tell the lead agent. The rule in
`scout/scout/mail/edge_verdict.py` must change first (see `mail-tests.md`, section M3).

## 6. Alerts and what to do

| Alert | Meaning | Action |
|---|---|---|
| "1 message held. Open Held." | Stalwart refused one message. It is in the folder `Held`. | Read the message. Read `last_error` in `ops.mail_ingest`. |
| "... messages cannot be delivered or held" | The import into `Held` failed. The message is in R2. The job tries again each hour. | Check that Stalwart runs. Check the worker log. If the alert comes again the next day, do section 6.1. |
| "... mail objects wait in R2 for more than 2 days" | The job did not deliver these messages. | Run `python -m scout.jobs.mail status`. Check `last_error`, the global pause and the mail server. |
| "The mail ingest job cannot read R2" | R2 refused the token. | Make a new R2 token. Write it into `worker.env`. Start the worker again. |
| "The mail ingest job cannot list R2 for more than 1 hour" | No answer from R2, or the egress rules refused the request. | Check the global pause and the provider `r2-mail-inbound` on the Jobs page. |
| "The mail ingest job did not list R2 for more than 1 hour" | The worker runs, but no run read the R2 list. The job never listed R2 (wrong host, provider off, pause), or the mail queue does not run. | Run `python -m scout.jobs.mail status`. Do section 3 steps 6 and 7 again. Read the worker log. |
| "The mail ingest job does not run" | `SCOUT_MAIL_INGEST` is on, but a setting is not valid. The worker runs with no mail ingest. | Read the worker log line `The mail ingest job is off, because its settings are not valid`. Correct the named key in `worker.env`. Start the worker again. |

The last three alerts come one time each day while the condition stays.
The maintenance loop of the worker writes the last two. It does not need a mail run.

Run one pass by hand and print the counts:

```sh
./dc.sh exec -T worker python -m scout.jobs.mail run-once
```

The R2 lifecycle rule deletes an object after 30 days. Act on the "2 days" alert before that time.

### 6.1 A message with the status `held_failed`

Stalwart refused the message by SMTP, and the import into `Held` failed. The message is only in R2.
The job tries the import again each hour. R2 deletes the object 30 days after the receive time.
Do these steps when the alert comes on a second day. Do them before day 25.

1. List the messages. The key shows the receive time (`inbound/<date>T<time>Z-...`):

   ```sh
   q "SELECT r2_key, size_bytes, attempts, first_seen_at, last_error FROM ops.mail_ingest WHERE status = 'held_failed' ORDER BY r2_key"
   ```

2. Save a copy first. Open the Cloudflare dashboard: R2, bucket `scout-mail-inbound`, the object with that key.
   Download it. The file is the complete message (`.eml`). Keep it on your computer. A mail program can open it.
3. Read `last_error`. The text after `Held import failed:` names the error:

   | Text | Cause | Action |
   |---|---|---|
   | `MailUnavailable` | Stalwart did not answer. | Start the mail server. The next attempt comes in one hour. |
   | `MailAuthFailed` | Stalwart refused the worker key. | Write the lines of `secrets/mail_jmap_worker` into `worker.env` again. Start the worker again. |
   | `MailRequestRefused` | Stalwart refused the upload, for example because of its size. | Tell the lead agent. Give `size_bytes`. |
   | `RuntimeError` or `JmapMethodError ...` | Stalwart refused the import, for example a full quota. | Read the Stalwart log. Tell the lead agent. |

4. After the correction, start one run by hand. The option makes a new import attempt at once:

   ```sh
   ./dc.sh exec -T worker python -m scout.jobs.mail run-once --retry-held
   ```

   `held=1` means: the message is in `Held`, and the job deleted the object. `held_failed=1` means: read `last_error` again.
5. If the import does not work before day 25, the saved file of step 2 is your copy of the message.
   The mail server has no IMAP, so no mail program can put the file into a mailbox.
   1. Open the saved `.eml` file in a mail program on your computer (Apple Mail or Thunderbird) and read it.
   2. Keep the file in a safe place. Write the R2 key in its name.
   3. Tell the lead agent. Give `r2_key`, `size_bytes` and `last_error`. Do not give the message.
   4. Do not delete the object in R2. The job imports it when the cause is gone. R2 deletes it on day 30.
6. After day 30 the object is gone. The row keeps the status `held_failed`. Mark it, so that the daily alert stops:

   ```sh
   q "UPDATE ops.mail_ingest SET object_deleted_at = now(), last_error = left('Object deleted by R2. Copy saved by hand. ' || coalesce(last_error, ''), 500), updated_at = now() WHERE r2_key = '<key>' AND status = 'held_failed'"
   ```

Limit: the job can import a message of 25 MiB (the Cloudflare limit) plus its two headers.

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
| T1 case 6b (forged `Authentication-Results` header is below the Cloudflare header, section 5.4) | | |
| 5.4 step 8 (Cloudflare header on a message with no forged header) | | |
| T1 case 7 (`scoutguide.net` sender) | | |
| T1 case 8 (null sender) | | |
| 5.2 mail server off for 2 hours, 20 messages | | |
