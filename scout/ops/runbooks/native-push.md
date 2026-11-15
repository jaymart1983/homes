# Runbook: native mail push and the badge in the phone apps (work package M8b)

The owner runs these steps. An agent never runs them. An agent does not hold the APNs key or the FCM key.
After these steps:

- The iPhone app and the Android app show a notification for each new mail in 60 seconds or less (estimate),
  also when the phone is locked and the app is closed. A tap opens the thread.
- The badge of the app equals the count of unread threads of the Inbox.

Facts about the design:

- The worker sends each native push through `scout.egress`. The provider `apns` (class `push`) allows only
  `api.push.apple.com` and `api.sandbox.push.apple.com`. The provider `fcm` allows only
  `fcm.googleapis.com/v1/projects/` and `oauth2.googleapis.com/token`.
- The two providers are off after install. With the global pause on, or with a provider off, the worker
  sends no push of that type and writes no ledger row. The push messages wait in `ops.outbox` for 24 hours.
- Web Push (`pwa-push.md`), APNs and FCM are independent. A fault of one type does not stop the others.
- A notification holds the sender name, the subject, an app path and the badge number. It never holds
  message text or an image. "Hide sender and subject" in Settings gives only "New mail".
- The app address is `https://app.scoutguide.net`.

## 0. Before you start

Check each item:

1. `mail-push.md` is done (M8a). A new mail gives a Web Push notification.
2. The iPhone has the TestFlight build of `mobile-ios.md` (MOB-02). The Android phone has the internal build of
   `docs/rebuild/runbooks/mob-03-android.md` (MOB-03). Each build must be newer than this package, because
   the badge method is in the app.
3. You have the APNs auth key (`.p8`), its Key ID and the Apple Team ID (owner action 6.4).
4. You have the file `~/.scout-guide/android/fcm-service-account.json` on the Mac (owner action 6.7).
5. The release with the migration `1100_m8b_native_push.sql` is deployed (`deploy.md`).

Rules for the keys:

1. Do not paste a key in a chat, a ticket, a commit or a note.
2. Do not put a key in an env file. Each key is a file secret of the worker.

## 1. Write the two secret files

Copy the two files from the Mac to the Unraid server with your own tool. Then do these steps on the server:

```sh
SECD=/mnt/user/appdata/scout/secrets
# The APNs key: the full text of the .p8 file, with the BEGIN line and the END line.
install -m 400 /dev/null "$SECD/apns_key"
cat /path/to/AuthKey_XXXXXXXXXX.p8 > "$SECD/apns_key"
# The FCM key: the full service-account JSON file.
install -m 400 /dev/null "$SECD/fcm_service_account"
cat /path/to/fcm-service-account.json > "$SECD/fcm_service_account"
chown 10001:10001 "$SECD/apns_key" "$SECD/fcm_service_account"
chmod 400 "$SECD/apns_key" "$SECD/fcm_service_account"
ls -ln "$SECD"
```

The `ls -ln` output must show `-r--------` and `10001 10001` for each file. Delete the copies in `/path/to/`.

If you have only one of the two keys, make the other file empty. An empty file means: no push of that type.

## 2. Add the secrets to the worker

1. Open `/mnt/user/appdata/scout/compose.yml` (or the compose file of your deploy).
2. Add the two names to the worker and to the secret list:

   ```yaml
   services:
     worker:
       secrets:
         - realtyapi_key
         - anthropic_key
         - apns_key
         - fcm_service_account
   secrets:
     apns_key:
       file: ${SCOUT_SECRETS_DIR:-/mnt/user/appdata/scout/secrets}/apns_key
     fcm_service_account:
       file: ${SCOUT_SECRETS_DIR:-/mnt/user/appdata/scout/secrets}/fcm_service_account
   ```

   Keep each secret that the file already has.

3. Open `/mnt/user/appdata/scout/env/worker.env`. Set these lines:

   ```
   SCOUT_APNS_KEY_ID=<the Key ID of the APNs key, 10 characters>
   SCOUT_APNS_TEAM_ID=<the Apple Team ID, 10 characters>
   SCOUT_APNS_ENV=
   ```

   Keep `SCOUT_APNS_ENV` empty for a TestFlight build. Empty means `production`.
   Use `sandbox` only for a build that Xcode installs directly on the phone.

4. Start the worker again and read its log:

   ```sh
   cd /mnt/user/appdata/scout/ops
   ./dc.sh up -d worker
   ./dc.sh logs --since 2m worker | grep -i -E "apns|fcm" || echo "no native push error"
   ```

   The result must be `no native push error`. An error line names the bad setting. It never shows a key.

## 3. Turn on the providers

```sh
./dc.sh exec -T db psql -X -U scout -d scoutguide -v ON_ERROR_STOP=1 -c \
  "update jobs.provider set enabled = true, paused_until = null, block_count = 0 where key in ('apns', 'fcm')"
```

The global pause (`egress.global_pause`) must be off, or the worker sends no push.

## 4. Turn on push in each app

Do these steps on the iPhone and on the Android phone:

1. Open the Scout Guide app. Sign in.
2. Open Settings > Devices and push. Tap "Turn on push". Allow notifications.
3. The device list must show a new row: "iPhone app ..." or "Android app ...".
4. If the same phone also has a row of the installed web app (for example "iPhone, Safari"), remove that row.
   If you keep it, each mail gives two notifications on that phone.

Check the rows:

```sh
./dc.sh exec -T db psql -X -U scout -d scoutguide -c \
  "select id, user_id, platform, device_label, disabled_at from ops.push_subscription order by id"
```

The table must show one `ios` row and one `android` row. The query does not show a device token.

## 5. Acceptance tests

Record each result in `docs/rebuild/phase-6-record.md`.

| Test | Steps | Pass |
|---|---|---|
| T1 Test push | In Settings > Devices and push, tap "Send a test push". | Each app shows "Scout Guide test" within 2 minutes. |
| T2 iPhone, locked and closed | Close the app in the app switcher. Lock the iPhone. Send a mail to the mailbox of that person from an outside account. Measure the time from "accepted" in the sender account to the notification. | The notification shows in 60 seconds or less. The title is the sender name. The text is the subject. |
| T3 Android, locked and closed | The same steps on the Android phone. | The same result. The channel is "Scout mail". |
| T4 Tap | Tap the notification of T2 and of T3. | The app opens the thread of that mail. |
| T5 Badge | Leave 3 threads unread in the Inbox. Send one more mail. | The iPhone app icon shows 4. On Android, a long press on the app icon shows 4, or the icon shows a dot (the launcher decides). |
| T6 Badge after reading | Open the app. Read 2 threads. Go to the Home Screen. | The iPhone badge shows 2. |
| T7 Badge zero | Read each thread. Go to the Home Screen. | The iPhone shows no badge. Android shows no mail notification and no dot. |
| T8 Hide | Turn on "Hide sender and subject". Send a mail. | The notification shows only "New mail". Turn the switch off again. |
| T9 Junk | Send a mail that goes to Junk (for example the GTUBE test text). | No notification. |

The ledger shows each request:

```sh
./dc.sh exec -T db psql -X -U scout -d scoutguide -c \
  "select at, provider_key, host, outcome, status_code from jobs.request_log
    where provider_key in ('apns', 'fcm') order by id desc limit 10"
```

The outcome must be `ok`. The host `oauth2.googleapis.com` shows about one time each hour.

## 6. If a phone shows no notification

Read the worker log first: `./dc.sh logs --since 15m worker | grep -i -E "apns|fcm|push"`.

| Sign | Cause | Fix |
|---|---|---|
| No `apns` or `fcm` ledger row | The provider is off, the global pause is on, or the worker has no key | Do steps 1 to 3 again. |
| Log: `APNs refused the key` with `InvalidProviderToken` | The Key ID, the Team ID or the key file is wrong | Check `SCOUT_APNS_KEY_ID`, `SCOUT_APNS_TEAM_ID` and the file `apns_key`. Start the worker again. |
| Ledger: `apns`, status 400, outbox error `BadDeviceToken` | The build and `SCOUT_APNS_ENV` do not agree. A TestFlight build needs `production`. An Xcode build needs `sandbox`. | Correct `SCOUT_APNS_ENV`. Start the worker again. The iPhone row stays on for the first 4 failures. If Settings shows the row as off (5 failures in sequence), tap "Renew push" in the app. |
| Ledger: `apns`, status 410 | The app is removed from the phone, or the token is old | Open the app. Tap "Renew push" (or "Turn on push"). The tap always sends the token to the server again. |
| Log: `The Google token host refused the FCM service account` | The file `fcm_service_account` is wrong or the key is deleted in the Google console. A clock that is wrong by minutes gives the same result. | Make a new key (mob-03-android.md step 2). Do step 1 again. Check the clock of the server. |
| Log: `FCM refused the access token`, status 403 | The Firebase Cloud Messaging API is off for the project, or the service account has no right | Turn on the API in the Firebase console. Use the key of the Firebase Admin service account. |
| Ledger: `fcm`, status 404, and the Android row is off (`UNREGISTERED`) | The app is removed from the phone, or the token is old | Open the app. Tap "Renew push" (or "Turn on push"). The tap always sends the token to the server again. |
| Log: `FCM refused the access token or the project`, status 404 with no `UNREGISTERED`, or `SENDER_ID_MISMATCH` | The `project_id` of the file `fcm_service_account` is wrong, or the service account and `google-services.json` are from different Firebase projects | Use the key of the same Firebase project as the app (mob-03-android.md step 2). Do step 1 again. The Android rows stay on. |
| Ledger: `fcm`, status 429 | The FCM quota is used | The provider has a pause of 1 hour. Three in sequence turn it off and show an alert. |
| Outcome `denied` | The host or the path is not in the provider row | Do not change the row without a review. Record the host from the ledger. |
| Android: the notification is late with the phone at rest | Battery saving of the phone | In the phone settings, set the battery mode of Scout Guide to "Unrestricted". |

A refused key is not a fault of a phone. The device rows stay on. A waiting push tries again 5 times in
about 30 minutes. Then it ends. A push that is older than 24 hours is not sent.

A push for a phone type with no key, or with a provider row that is off, ends after 1 hour. Thus the
phones get no group of old notifications when you add the key or turn on the provider.

## 7. Change a key

1. APNs: make a new key in the Apple Developer account. Write it to `apns_key` (step 1). Set the new
   `SCOUT_APNS_KEY_ID`. Start the worker again. Then revoke the old key.
2. FCM: make a new service-account key in the Firebase console. Write it to `fcm_service_account` (step 1).
   Start the worker again. Then delete the old key in the console.

The phones need no change after a new key. The device tokens stay valid.

## 8. Turn native push off

```sh
./dc.sh exec -T db psql -X -U scout -d scoutguide -c \
  "update jobs.provider set enabled = false where key in ('apns', 'fcm')"
```

The Web Push of the installed web app continues to work.

## 9. Limits

1. The server sets the badge with each mail push. The app sets it again at each start and each resume.
   When a person reads mail on an other device, the badge of a closed app stays until the next mail or the
   next app start.
2. Android has no number on the app icon without a notification. The launcher shows a dot or the count of
   the newest mail notification. When the count is 0, the app removes its mail notifications.
3. The worker sends no notification for the shared alerts mailbox (`mail-push.md`).
