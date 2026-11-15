# AA-01 Android Auto app: owner runbook

This runbook gives the owner steps for the Scout car app (`scout/mobile/android/car`). The build agent wrote the code and ran the unit tests on the Mac. The agent did not do the steps below, because they need a phone, the Desktop Head Unit, the car or Play Console.

- The car app is a module of the Android app `net.scoutguide.app`. It is not a second app.
- Category: point of interest. Template: `PlaceListMapTemplate`. Android Auto draws the map.
- The car app sends one request only: `GET https://app.scoutguide.net/api/near`. It uses a car code (a device token with the scope `near:read`).
- The server does not store the position. The access log of the app container shows `GET /api/near?[position removed]` for each car request.
- A request with no radius uses the radius of its layer: 5 km for listings and places, 25 km for events, 100 km for campgrounds.
- The car app has no foreground service and no background location permission. It reads the position only while Android Auto holds the car session.

## What the agent tested on the Mac

| Check | Result |
|---|---|
| Server unit tests (`scout/tests/app/test_aa01_unit.py`) | Pass |
| Server database tests (`scout/tests/app/test_aa01_near_db.py`). The `near:read` token gets 403 on each other route of the app. The test reads the route list of the app. | Pass. See the note about migration `1040` in the package report. |
| Kotlin unit tests and Robolectric screen tests (`:car:testDebugUnitTest`) | Pass |
| Android lint of the car module and the app | Pass, warnings only |
| Debug APK build with the car module | Pass |
| Static checks in CI (`scout/tests/mobile_android/test_android_car.py`) | Pass |
| Desktop Head Unit, car, "Navigate", `isAppDrivenRefreshEnabled()`, Play Console | Not run. Steps 3 to 7 below. |

Run the local checks again with:

```sh
scout/mobile/android/scripts/check-android.sh
```

## Before you start

1. MOB-03 is done: the Scout app from the Play internal track is on the Android phone (`docs/rebuild/runbooks/mob-03-android.md`).
2. The server has the migration `1110_aa_01_device_token.sql` and the build with `GET /api/near`.
3. The Android Auto app is on the phone.

## Step 1. Make a car code

1. Open `https://app.scoutguide.net/settings` on the Mac.
2. Go to "Car app". Click "New car code". The page shows a QR code one time.
3. Leave the page open for step 2.

A car code stops after one year. You can have 5 codes. "Remove" stops a code immediately.

## Step 2. Connect the phone

Use one of these methods.

- Method A (QR code): scan the QR code with the camera of the Android phone. Tap the link. The setup screen "Scout car app" opens. Tap "Connect".
- Method B (same phone): open Scout on the phone, then Settings, "Car app", "New car code". Tap "Connect this phone". Tap "Connect".
- Method C (paste): tap "Copy code" in Settings. Open the setup screen from the car screen ("Set up on phone", then the notification on the phone). Paste the code. Tap "Connect".

Then:

1. Tap "Allow location and alerts". Permit the location "While using the app" and the notifications.
2. The setup screen shows "Connected".

If the camera opens a browser page with the button "Open in the Scout app", tap that button. This occurs when Android did not verify the App Link.

## Step 3. Desktop Head Unit test (acceptance check)

1. In Android Studio, open SDK Manager, then "SDK Tools". Install "Android Auto Desktop Head Unit Emulator".
2. On the phone, open Android Auto settings. Tap "Version" 10 times to turn on the developer mode.
3. In the Android Auto developer settings, turn on "Unknown sources". This lets a debug build show on the Desktop Head Unit.
4. Install a debug build on the phone:

   ```sh
   cd scout/mobile && npm run sync:android
   cd android && ./gradlew :app:assembleDebug
   adb install -r app/build/outputs/apk/debug/app-debug.apk
   ```

   A debug build has a different signature from the Play build. Remove the Play build first, or use a second phone. Connect the debug build again with a car code (step 2).
5. In the Android Auto menu on the phone, select "Start head unit server".
6. On the Mac:

   ```sh
   adb forward tcp:5277 tcp:5277
   ~/Library/Android/sdk/extras/google/auto/desktop-head-unit
   ```

7. On the Desktop Head Unit, open the app list and start "Scout".
8. Make sure of these results:

   | Check | Expected result |
   |---|---|
   | List | 6 rows or fewer: price, beds and baths, then the distance and the street |
   | Map | One marker for each row. The marker label is the price in thousands, for example "625". |
   | "Layers" | Listings, Events, Campgrounds, Places. A tap changes the list. |
   | Row tap | The detail screen shows 4 rows or fewer and the buttons "Navigate" and "Later". |
   | "Navigate" | Google Maps starts a route to the point. |
   | "Later" | The phone shows a notification. A tap opens the listing in the Scout app. |
   | Refresh button | The list loads again. |

9. Read the host test result. Open the setup screen on the phone (step 2, method C), or run:

   ```sh
   adb logcat -d -s ScoutCar | grep "Host test"
   ```

   The line has this form: `isAppDrivenRefreshEnabled=<true or false>, Car API level <n>, host <package>, <date>`.
10. Write the line in the table of step 6.

## Step 4. Play Console: Android Auto form factor (owner action 6.9)

1. Open Play Console, then the app `net.scoutguide.app`.
2. Go to "Test and release", "Advanced settings", "Form factors".
3. Add "Android Auto". Accept the terms.
4. Upload a new release bundle to the internal testing track (`docs/rebuild/runbooks/mob-03-android.md`, steps 3 and 4). Use a higher version code.

Keep the build on the internal track. The closed, open and production tracks start a car review by Google.

## Step 5. Car test (acceptance check)

Do the first test in a parked car.

1. Install the build from the Play internal link on the phone. A sideloaded build does not show on a real car screen.
2. Connect the phone with a car code (steps 1 and 2).
3. Connect the phone to the car. Open "Scout" in the app list of the car screen.
4. Do the checks of the table in step 3.
5. Read the host test result on the setup screen of the phone. Write it in the table of step 6.
6. Then let a passenger examine the list while the car moves. Make sure that the list changes as step 6 says.

Read the Utah and Idaho driver distraction statutes before the first drive.

## Step 6. Record of `isAppDrivenRefreshEnabled()`

| Host | Date | Result line | List update that you saw |
|---|---|---|---|
| Desktop Head Unit | | | |
| Car | | | |

The app uses the result in this way (`ListUpdatePolicy` in `DrivePolicy.kt`):

| Result | List update while the car moves |
|---|---|
| `true` | The list changes after each 200 m of movement. |
| `false` | The app gets a new list after each 200 m, but it holds the list. The list changes when the person taps the refresh button of Android Auto, or opens the app from an alert. A list with the same rows gets new distances immediately. |

If the result is `false` in the car, do not expect an automatic list. The alerts still come.

## Step 7. Token check on the live server (optional)

The database test proves that a car code gets 403 on each other route. To see it on the live server, use a new code that you remove afterward. Put the code in a shell variable. Do not write it in a file.

```sh
read -rs CODE
curl -s -o /dev/null -w '%{http_code}\n' -H "Authorization: Bearer $CODE" 'https://app.scoutguide.net/api/near?lat=40.57&lon=-111.86'
curl -s -o /dev/null -w '%{http_code}\n' -H "Authorization: Bearer $CODE" 'https://app.scoutguide.net/api/listings.geojson'
unset CODE
```

Expected: `200`, then `403`. Then remove the code in Settings.

To make sure that the server log has no position, run this command on the server after the first car request:

```sh
/mnt/user/appdata/scout/ops/dc.sh logs --tail 500 app | grep '/api/near' | tail -3
```

Expected: each line shows `/api/near?[position removed]`. No line shows `lat=` or `lon=`. Cloudflare is before the server. The owner's Cloudflare account can show the full request URL in its own logs, if the owner turns on such a log.

## Alerts

- The car shows an alert for a new listing (7 days) that matches one of your saved searches with the notify value "feed" or "push".
- One alert each 60 seconds at most. One alert for each listing.
- A tap on the alert opens the detail screen on the car screen.

## Troubleshooting

| Symptom | Cause and action |
|---|---|
| "Scout" is not in the car app list | The build is not from Google Play, or the Android Auto form factor is missing (step 4). On the Desktop Head Unit, turn on "Unknown sources". |
| "Connect the car app in Scout on the phone" | The phone has no car code. Do steps 1 and 2. |
| "The car code does not work" | The code was removed or it is older than one year. Make a new code. |
| "Scout needs the location permission of the phone" | Tap "Allow on phone" in a parked car. Permit the location on the phone. |
| The list stays in the loading state | The phone has no position. Go outdoors. If the list loads only while the Scout app is open on the phone, tell the build agent: the car app then needs a foreground location service (see the followups of AA-01). |
| "Scout has no connection" | The phone has no network, or the server is down. Tap the refresh button. |
| No alert comes | Notifications are off for Scout, or no saved search has notify "feed" or "push". |
