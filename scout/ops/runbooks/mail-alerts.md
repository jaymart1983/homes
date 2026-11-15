# Runbook: alert parser and mail links (work package M9)

Design: `docs/rebuild/design/subsystem-mail.md` section 10.1 and section 13, row M9.

The alert parser reads the Inbox of `alerts@scoutguide.net`. It finds the listings in each portal alert message.
It writes one row for each listing into `core.mail_alert_item`.
For a listing that Scout has, it writes one history row of kind `alert` and one link from the mail thread to the listing.

## 1. State of this version

- The parsers for Redfin, Zillow and Realtor.com are fitted to **synthetic** messages only.
- No real portal message was used. Thus the parse result on real mail is not known.
- The job is **off** after install. Do sections 2 and 3 before you turn it on.

## 2. Rules that the parser obeys

- It reads only messages in the Inbox of `alerts` that have the verdict `alert=allowed`. It never reads `Quarantine`.
- It calls only read methods of the mail server. It does not change, move or delete a message.
- It never opens a link of a message. It reads a link address only as text, to find the property ID.
- It never changes a row of `core.listing`. Only API data changes a listing.

## 3. Owner action 4.10: save alert messages and count the result

Do these steps on your Mac. Do not put the messages into the repository.

1. Make a private folder outside the repository, for example `~/scout-private/alerts/`.
2. Save about 20 alert messages of each portal as `.eml` files into that folder.
   In Apple Mail: select a message, then use File > Save As with the format "Raw Message Source".
   Give each file the ending `.eml`.
3. Use messages of different types: new listing, price change, open house, status change.
4. Run the count. The command sends no request and prints no text of a message:

   ```sh
   cd scout
   uv run --locked python -m scout.connectors.alert_mail_parsers eval ~/scout-private/alerts
   ```

5. Read the result. Each portal line must show `PASS`. A line shows `PASS` only when these conditions are true:
   - The portal has 20 alert messages or more.
   - The parser found one listing or more in each alert message.
   - 95 percent or more of the found listings have an address and a price.
6. Compare the listing counts. The report has one line for each file: `<file name>: <portal>, <n> listings, <m> with a price`.
   Open each message and count its listings. Each count must be the same as `<n>`.
   A larger count in the message means that the parser missed a listing. A smaller count means that the parser
   read a text that is not a listing, for example the postal address of the portal in the footer.
7. If a saved file is not a listing alert (for example a market report), name it with `--no-listing`.
   Use the option one time for each file. The file is then not in the message count:

   ```sh
   uv run --locked python -m scout.connectors.alert_mail_parsers eval ~/scout-private/alerts --no-listing report-1.eml
   ```

8. If a portal line shows `FAIL` or a count of step 6 is different, do not turn the job on.
   Tell the build agent the portal name, the counts and the file lines that show `FAIL`.
   The agent then fits the parser of that portal to the real layout.
9. Read the postal address in the footer of one message of each portal. Compare it with the comment
   "The footer addresses" in `scout/scout/connectors/alert_mail_parsers.py`. Tell the build agent each difference.
10. Read the `From` domain of one message of each portal. Add each domain to `ops.mail_alert_sender`
   (`scout/ops/runbooks/mail-ingest.md` section 4). The parser knows these domains and their subdomains:
   `redfin.com`, `zillow.com`, `realtor.com`.
11. Register `alerts@scoutguide.net` as the alert address at each portal.

## 4. Turn the job on (owner, on Unraid)

Conditions: the mail ingest job runs (`SCOUT_MAIL_INGEST=on`), and section 3 shows `PASS` for each portal that you use.

1. Apply the migrations `1060_m9_mail_alerts.sql` and `1061_m9_fail_reason_error.sql` with the deploy runbook (`scout/ops/runbooks/deploy.md`).
2. Run one pass by hand. This works while the switch is off:

   ```sh
   ./dc.sh exec -T worker python -m scout.jobs.mail_alerts run-once
   ./dc.sh exec -T worker python -m scout.jobs.mail_alerts status
   ```

3. Read the counts. `error=None` must show. `parse_failed` must be small.
   A text such as `error=CheckViolation for one message` means that one message caused an error.
   The run did not stop. That message has one row with `fail_reason = 'error'`. Tell the build agent.
4. Set `SCOUT_MAIL_ALERT_PARSER=on` in `worker.env`. Start the worker again.
5. The worker then runs the parser each 5 minutes on the queue `mail`.

To stop the job: set `SCOUT_MAIL_ALERT_PARSER=` (empty) and start the worker again. No row is lost.

## 5. Acceptance checks on the real server

Record each result in `docs/rebuild/research/mail-tests.md`.

| Check | How |
|---|---|
| 95 percent or more of the listings give an address and a price | Section 3, steps 5 and 6, on the 20 saved messages of each portal. |
| Zero requests to a portal or a tracking host | `SELECT host, count(*) FROM jobs.request_log WHERE at > now() - interval '1 day' GROUP BY host` shows no portal host and no tracking host. The egress rules of the worker also refuse each such host. |
| An unknown layout gives one `parse_failed` row and the message stays | `SELECT email_id, fail_reason FROM core.mail_alert_item WHERE parse_status = 'parse_failed'`. Open the message in Mail > Alerts. |
| Two runs add zero rows the second time | Run `run-once` two times. The second run shows `messages=0`. |
| A forged alert in `Quarantine` gives zero rows | Send a message to `alerts@scoutguide.net` from your Gmail account. It goes to `Quarantine`. Run `run-once`. `SELECT count(*) FROM core.mail_alert_item WHERE sender_domain = 'gmail.com'` shows 0. |
| A linked thread shows on the listing panel, also after a new reply | Open a matched listing in Scout. The section "Mail" shows the alert. In the thread view of a personal message, use "Link to…" and paste the Scout link of a listing. Reply to the message. The listing panel still shows the thread. |

## 6. Useful queries

```sql
-- Result by portal.
SELECT portal, parse_status, match_status, count(*) FROM core.mail_alert_item GROUP BY 1, 2, 3 ORDER BY 1, 2, 3;
-- Alerts that matched no listing.
SELECT received_at, portal, address_text, price FROM core.mail_alert_item
 WHERE match_status IN ('unmatched', 'ambiguous') ORDER BY received_at DESC LIMIT 50;
-- State of the job.
SELECT * FROM ops.mail_alert_state;
```

To parse one message again after a parser change, delete its rows. The next full run reads it again:

```sql
DELETE FROM core.mail_alert_item WHERE email_id = '<email id>';
UPDATE ops.mail_alert_state SET email_state = NULL;
```

The delete does not remove the `core.listing_event` row and the link of an earlier match.

## 7. Mail links in the app

- The listing panel and the place panel show the section "Mail" when a thread is linked.
- The thread view shows the linked rows. "Link to…" takes a pasted Scout link (`/l/<id>`, `/p/<id>`, `/e/<id>`) or the text `listing 12`.
- A link of your personal mailbox shows only for you. A link of the alerts mailbox shows for both persons.
- The "×" control removes the link. The message stays.
