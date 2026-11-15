# Runbook: install the app, turn on Web Push, test "Drive with me" (work package MOB-01)

The owner runs these steps. An agent never runs them.
After these steps:

- Scout installs on the iPhone Home Screen and in Chrome on Android.
- A saved search with "Push" sends one push message to each phone for each batch of new matches.
- "Drive with me" shows the 4 nearest listings and keeps the screen on.

Facts about the design:

- The worker sends each push through `scout.egress` (provider `web-push`, class `push`).
  The provider row allows only `web.push.apple.com`, `fcm.googleapis.com` and `updates.push.services.mozilla.com`.
- The worker runs the push step one time each minute. With the global pause on, or with the provider off,
  the worker sends no push and writes no ledger row. The push messages wait in `ops.outbox` for 24 hours.
- "Drive with me" loads the marks one time (`GET /api/drive/marks`). It sends no request for each position.
  It sends no data-source request.

## 0. Before you start

Check each item:

1. The worker runs (`worker.md`). `./dc.sh ps` shows `worker`.
2. The release has the migration `0120_mob01_push.sql`:

   ```sh
   cd /mnt/user/appdata/scout/ops
   ./dc.sh exec -T db psql -X -At -U scout -d scoutguide -c \
     "select count(*) from public.schema_migrations where version = '0120'"
   ```

   The result must be `1`. If it is `0`, deploy the new release first (`deploy.md`).
3. The iPhone has iOS 16.4 or later for push. It has iOS 18.4 or later for the screen wake lock.
   Look in Settings > General > About.
4. The Android phone has a current Chrome.

## 1. Make the VAPID key pair

The key pair identifies Scout to the push services. Make it one time. A new key pair stops each old
subscription. Each phone must then turn on push again.

1. Make the pair in the worker container:

   ```sh
   cd /mnt/user/appdata/scout/ops
   ./dc.sh exec -T worker python -m scout.jobs.push keys
   ```

   The output has two lines with values. Do not paste the output in a chat, a ticket or a commit.
2. Write the private key to `worker.env`. Write the public key to `app.env` and to `worker.env`:

   ```sh
   ENVD=/mnt/user/appdata/scout/env
   # Replace the two values with the values of step 1.
   sed -i "s|^SCOUT_VAPID_PRIVATE_KEY=.*|SCOUT_VAPID_PRIVATE_KEY=<private value>|" "$ENVD/worker.env"
   sed -i "s|^SCOUT_VAPID_PUBLIC_KEY=.*|SCOUT_VAPID_PUBLIC_KEY=<public value>|" "$ENVD/app.env"
   sed -i "s|^SCOUT_VAPID_PUBLIC_KEY=.*|SCOUT_VAPID_PUBLIC_KEY=<public value>|" "$ENVD/worker.env"
   ```

   If a file has no such line, add the line at the end of the file.
   The worker checks that the public key in `worker.env` belongs to the private key.
   On a mismatch, the worker sends no push and logs "do not match".
3. Optional: set the contact for the push services in `worker.env`, for example
   `SCOUT_VAPID_SUBJECT=mailto:<your address>`. Empty means `https://app.scoutguide.net`.
4. Keep a copy of the private key in the password manager.
5. Start the app and the worker again:

   ```sh
   ./dc.sh up -d --force-recreate app worker
   ```

6. Check the worker log. These lines must not show: "SCOUT_VAPID_PRIVATE_KEY is not set",
   "SCOUT_VAPID_PUBLIC_KEY is not set" and "do not match":

   ```sh
   ./dc.sh logs --since 5m worker | grep -i -E "vapid|web push" || echo "no push warning"
   ```

## 2. Turn on the provider `web-push`

Each provider is off after install. Turn on only `web-push` in this step:

```sh
./dc.sh exec -T db psql -X -U scout -d scoutguide -v ON_ERROR_STOP=1 -c \
  "update jobs.provider set enabled = true, paused_until = null, block_count = 0 where key = 'web-push'"
```

The global pause (`egress.global_pause`) must be off, or the worker sends no push.
Check it on the Jobs page, or with:

```sh
./dc.sh exec -T db psql -X -At -U scout -d scoutguide -c \
  "select value from ops.setting where key = 'egress.global_pause'"
```

The value `false` means "off".

## 3. Install Scout on the iPhone (the wife's phone)

1. Open `https://app.scoutguide.net` in Safari. Log in.
2. Tap Share. Tap "Add to Home Screen". Tap Add.
3. Close Safari. Open Scout from the Home Screen icon. Log in again if Scout asks.
4. Tap Admin. The Settings tab opens. Find "Connected devices".
5. Tap "Turn on push on this device". Tap Allow.
6. Check: the page shows "Push is on for this device." The device list shows "iPhone, Safari (this device)".

## 4. Install Scout on the Android phone (the owner's phone)

1. Open `https://app.scoutguide.net` in Chrome. Log in.
2. Tap the Chrome menu. Tap "Install app" (or "Add to Home screen"). Tap Install.
3. Open Scout from the app icon.
4. Tap More > Settings > "Turn on push on this device". Tap Allow.
5. Check: the device list shows "Android phone, Chrome (this device)".

## 5. Test the push on both phones

1. On each phone, tap "Send a test push" in Admin > Settings > Connected devices.
2. Lock the phone. Wait 2 minutes at most.
3. Check: each phone shows one notification "Scout Guide test". A tap opens Settings.
4. Check the ledger. Each push has one row with the host of the push service:

   ```sh
   ./dc.sh exec -T db psql -X -U scout -d scoutguide -c \
     "select at, host, outcome, status_code from jobs.request_log
       where provider_key = 'web-push' order by id desc limit 10"
   ```

   The outcome must be `ok`. The hosts are `web.push.apple.com` (iPhone) and `fcm.googleapis.com` (Android).

If a phone shows no notification:

| Sign | Cause | Fix |
|---|---|---|
| No `web-push` row | The provider is off, the global pause is on, or the worker has no key | Do steps 1 and 2 again. |
| Outcome `http_error`, status 401 or 403 | The phone subscribed with an other public key, for example before a new key pair, or `app.env` has a public key of an other pair | Check that `app.env` and `worker.env` have the same public key (step 1). Then turn on push again on that phone. |
| Outcome `http_error`, status 404 or 410 | The subscription is gone | Turn on push again on that phone. |
| Outcome `denied` | The endpoint host is not in the provider row | Record the host from the ledger. Do not add a host without a review. |
| The iPhone shows no "Turn on push" button | Scout runs in a Safari tab | Open Scout from the Home Screen icon. |

A status 401 or 403 is a fault of one phone. The push to that phone ends. The other phone still gets
its push. The second 401 or 403 in sequence turns off that phone in the device list.
A status 429 pauses the provider for 1 hour. Three in sequence turn it off and show an alert.

The app sends the keys of each phone again one time each day. This daily sync never adds a device and
never turns on a device that is off. A device that a person removed in Settings stays removed.
A phone with an old key, or with no device on the server, ends its subscription at the daily sync.
Settings then shows "Turn on push on this device".

## 6. Test a saved search with push

CI proves the full path with a synthetic match (`scout/tests/egress/test_mob01_push_db.py`).
On the live system, use a real saved search:

1. On the map, set the filters for the homes that you want. Save the search with notify "Push".
2. Wait for the next listing refresh with a new home that matches.
3. Check: each phone shows one notification "New match: <search name>". A tap opens the listing.
4. Check: one batch of matches gives one notification on each phone, not one for each home.

## 7. Test "Drive with me" on both phones

Read the Utah and Idaho rules about phone use while driving before the first drive.
A passenger operates the phone, or the phone is in a dash mount.

1. Write down the time. Open Scout from the Home Screen icon. Go to the map.
2. Tap the chip "Drive". Allow the location.
3. Check: four cards show the nearest listings with price, beds, baths, size, days on market and distance.
   A "New" or "Price change" mark shows on some cards.
4. Drive for 10 minutes. Check: the map follows the car. The cards change. The screen stays on.
   The status line shows "Screen stays on". On an iPhone with iOS older than 18.4 it shows
   "can turn off". Then set Auto-Lock to Never for the drive.
5. Optional: turn on "Voice". A new listing that comes near is spoken.
6. Tap Stop. Check: the cards go. The screen can turn off again.
7. Do steps 1 to 6 on the other phone.
8. Check the ledger for the time of the drive. Replace the time:

   ```sh
   ./dc.sh exec -T db psql -X -U scout -d scoutguide -c \
     "select provider_key, count(*) from jobs.request_log
       where at >= '<start time>' and provider_key is distinct from 'web-push'
       group by 1"
   ```

   The drive itself makes no row. A row in this period comes from a scheduled job. Compare the times
   with the Jobs page. Record the result in `docs/rebuild/phase-1-report.md`.

## Rollback

- Turn off push for all users: `update jobs.provider set enabled = false where key = 'web-push'`.
- Remove the keys from `app.env` and `worker.env`. Run `./dc.sh up -d --force-recreate app worker`.
- A phone removes its own device in Admin > Settings > Connected devices.
