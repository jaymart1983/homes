# Runbook: mail notifications and the live mail screen (work package M8a)

The owner runs these steps. An agent never runs them.
After these steps:

- A new message shows in an open mail screen in 5 seconds or less. The screen sends no poll request.
- A new message gives one push notification on each phone of the mailbox user in 60 seconds or less.
- A fault of the listener gives one alert on the phone of the owner.

Facts about the design:

- The worker holds one JMAP event stream for each personal mailbox (`owner`, `wife`) on the network
  `mail-ingest`. The shared alerts mailbox has no stream.
- The worker closes each stream after 2 minutes and opens a new one. A revoked key thus gives an alert in
  about 3 minutes.
- A message in Junk, Trash, Drafts, Sent or Quarantine gives no notification. A message in Held gives the
  notice "1 message held". The owner gets the Held alert of the ingest job instead.
- A notification holds the sender name and the subject. It never holds message text.
  "Hide sender and subject" in Settings > Devices and push gives only "New mail".
- The worker sends each push through `scout.egress` (provider `web-push`). With the global pause on, or with
  the provider off, the worker sends no push.
- The iPhone app and the Android app get the same notification through APNs and FCM (M8b, `native-push.md`).
- The app address is `https://app.scoutguide.net`.

## 0. Before you start

Check each item:

1. Mail works: `mail.md`, `mail-api.md` and `mail-ingest.md` are done. A test message arrives in the Inbox.
2. Push works: `pwa-push.md` is done. "Send a test push" arrives on both phones.
3. `worker.env` has `MAIL_JMAP_KEY_OWNER`, `MAIL_JMAP_ACCOUNT_OWNER`, `MAIL_JMAP_KEY_WIFE` and
   `MAIL_JMAP_ACCOUNT_WIFE` (`mail-ingest.md`).
4. `ops.mail_accounts` has the two personal rows:

   ```sh
   cd /mnt/user/appdata/scout/ops
   ./dc.sh exec -T db psql -X -At -U scout -d scoutguide -c \
     "select account_slot, user_id is not null from ops.mail_accounts where kind = 'personal' order by 1"
   ```

   The result must be `owner|t` and `wife|t`. If a row is missing, run `import-keys` (`mail-api.md`).

## 1. Turn on the listener

1. Open `/mnt/user/appdata/scout/env/worker.env`.
2. Set `SCOUT_MAIL_LISTENER=on`.
3. Start the worker again:

   ```sh
   cd /mnt/user/appdata/scout/ops
   ./dc.sh up -d worker
   ./dc.sh logs --since 2m worker | grep -i "mail listener"
   ```

4. The log must show `The mail listener is on for the accounts: owner, wife.`
   The first start also shows `stored its first state. It sends nothing.` for each account.

If the log shows `The mail listener is off, because its settings are not valid`, read the text after it.
It names the variable. It never shows a key.

## 2. Check the event stream of the mail server

The listener reads `GET /jmap/eventsource/?types=Email,EmailDelivery&closeafter=no&ping=30` on
`172.30.240.18:8080`. Check that the worker log has no line `The mail listener of the account ... is down`
5 minutes after the start. If the line shows `HTTP 404`, the Stalwart version uses a different path.
Then stop here and tell the build agent. Do not move the real addresses.

## 3. Tests (acceptance checks of M8a)

Run each test with the owner account and then with the wife account.

| # | Test | Pass |
|---|---|---|
| 1 | Open `https://app.scoutguide.net/mail` on a computer. Send a message to the address from an outside account. | The message shows in the list in 5 seconds or less after the ingest job delivers it. Do not press Refresh. |
| 2 | Leave the mail screen open for 10 minutes. Open the browser network log first. | The log shows one request `events` and no other new request. |
| 3 | Close Scout on the Android phone. Send a message. | A notification shows in 60 seconds or less. A tap opens the thread. |
| 4 | Do test 3 on the iPhone with Scout on the Home Screen. | Same result. |
| 5 | Send a message that goes to Junk (use the GTUBE test text). | No notification. |
| 6 | Turn on "Hide sender and subject" in Settings > Devices and push. Send a message. | The notification shows only "New mail". Turn the setting off again. |
| 7 | `./dc.sh stop mail`, wait 2 minutes, `./dc.sh start mail`. Wait 1 minute. Send a message. | The notification shows. |
| 8 | Disable the worker API key of the wife account on the mail server (`mail.md`). | The owner phone shows "Mail key refused" within 5 minutes. Enable the key again. The worker log shows `is connected again`. |
| 9 | Held: the test of `mail-ingest.md` that gives a held message for the wife account. | The wife phone shows "1 message held". The owner phone shows the Held alert of the ingest job. |

Write each result in `docs/rebuild/research/mail-tests.md`.

## 4. The 7-day soak before M11

M11 moves the real addresses only after 7 days with no missed notification on both phones.
Each day, compare the Inbox with the notifications of that day. Record each missed notification with its time.
This query shows the mail pushes and their state:

```sh
./dc.sh exec -T db psql -X -U scout -d scoutguide -c \
  "select state, count(*), max(created_at) from ops.outbox where dedupe_key like 'push:mail:%' group by 1"
```

## 5. Faults

| Sign | Cause | Action |
|---|---|---|
| Alert "Mail listener down" | The worker cannot open the stream for 5 minutes. | `./dc.sh ps mail`. Read `./dc.sh logs --since 10m mail`. Start `mail` again. |
| Alert "Mail key refused" | Stalwart refused a key (HTTP 401 or 403). | Run `apply-config.sh` again (`mail.md`). Copy the new worker lines to `worker.env`. Start the worker again. |
| No notification, no alert | Push is off on the phone, or the provider `web-push` is off. | Do the steps of `pwa-push.md` again. |
| The open screen does not update | The app lost its database connection, or a proxy holds the stream. | Reload the page. Read `./dc.sh logs --since 10m app` for `mail event hub`. |
| Too many notifications after an import | Many old messages arrived at one time. | More than 5 new messages in one step give one summary. Old mail with the `$seen` mark gives none. |

## 6. Turn it off

Set `SCOUT_MAIL_LISTENER=off` in `worker.env`. Start the worker again. Mail still arrives. The mail screen
then updates only with the Refresh button.
