# MOB-03 Android shell: owner runbook

This runbook gives the owner steps for the Android shell (`scout/mobile/android`). The build agent wrote and tested the code on the Mac. The agent did not do the steps below, because they need the owner's accounts, the phones or a live deploy.

- Package: `net.scoutguide.app`. Target API level 36. Minimum API level 24.
- Capacitor 8.6.0 (decision of MOB-02, recorded in `scout/mobile/capacitor.config.ts`).
- The shell loads `https://app.scoutguide.net` (`server.url`). Without a network, it shows the local page `offline.html`.
- The old app has the package `com.scout.app`. The new app does not replace it. You must remove the old app (step 8).

## What the agent tested on the Mac

| Check | Result |
|---|---|
| Unit tests of the link policy (`LinkPolicyTest`, 12 tests) | Pass |
| Unit tests of the HTTP error rule and the old launch intent rule (`ShellRulesTest`, 7 tests) | Pass |
| `GET /healthz` gives the CORS header only to the two shell origins (`scout/tests/mobile_android/test_healthz_cors.py`) | Pass |
| Android lint (debug) | Pass, warnings only |
| Debug APK build. Package `net.scoutguide.app`, target SDK 36 | Pass |
| A release build stops without the signing file, and when the signing file is in the repository | Pass |
| Signed release bundle (`.aab`) with a temporary key and a dummy `google-services.json` | Pass. The agent deleted the bundle and the key. |
| Static checks in CI (`scout/tests/mobile_android`, 16 tests) | Pass |

Run all local checks again with:

```sh
scout/mobile/android/scripts/check-android.sh --release
```

## Before you start

You need these items. Owner action numbers are from PLAN.md section 15.

1. Owner action 6.5: a Google Play developer account (25 USD, one time). In Play Console, verify one Android device, the contact email and the phone number.
2. Owner action 6.6: Android Studio, or JDK 21 and the Android SDK. The Mac already has JDK 21 (`/opt/homebrew/opt/openjdk@21`) and the SDK (`~/Library/Android/sdk`). The agent's builds used these.
3. Owner action 6.7: a Firebase project with the Android app `net.scoutguide.app`.
4. Owner action 6.8: the upload key (step 1 below).

## Step 1. Make the upload key (owner action 6.8)

Do this one time. Keep the key and its passwords outside the repository.

1. Make the folder for the key:

   ```sh
   mkdir -p ~/.scout-guide/android && chmod 700 ~/.scout-guide/android
   ```

2. Make the key. The command asks for a password. Use a new password and keep it in your password manager.

   ```sh
   /opt/homebrew/opt/openjdk@21/bin/keytool -genkeypair -keystore ~/.scout-guide/android/upload.jks \
     -storetype PKCS12 -alias upload -keyalg RSA -keysize 4096 -validity 10000 \
     -dname "CN=Scout Guide upload key"
   ```

3. Make the file `~/.scout-guide/android/upload-keystore.properties` with this text. Type the password yourself. Do not paste it in a chat.

   ```properties
   storeFile=/Users/<you>/.scout-guide/android/upload.jks
   storePassword=<password>
   keyAlias=upload
   keyPassword=<password>
   ```

4. Set the permissions: `chmod 600 ~/.scout-guide/android/*`.
5. Copy `upload.jks` and the properties file to a backup outside the Mac (for example an encrypted USB drive). Keep the password in the password manager.

The build reads the properties file from this path. To use another path, set `SCOUT_ANDROID_SIGNING_PROPERTIES=<path>`. A release build stops with an error if the file is missing or if it is in the repository.

If you lose the upload key, Play Console can reset it (Play App Signing keeps the app signing key). The reset takes some days.

## Step 2. Firebase and FCM (owner action 6.7)

1. Open the Firebase console with the existing Google account. Make a project, for example `scout-guide`. Turn off Google Analytics for the project.
2. Add an Android app with the package name `net.scoutguide.app`.
3. Download `google-services.json`. Copy it to `scout/mobile/android/app/google-services.json`. Git ignores this file. Do not commit it.
4. In Project settings > Service accounts, make one private key for the FCM HTTP v1 API. Store the JSON file as the worker file secret `fcm_service_account` on Unraid (`scout/ops/runbooks/native-push.md` step 1). Do not paste the key in a chat.

A release build stops if `google-services.json` is missing.

## Step 3. Build the release bundle

Run these commands on the Mac. Use a higher version code for each upload. The first upload can use 1.

```sh
cd scout/mobile
npm ci
npm run sync:android
export JAVA_HOME=/opt/homebrew/opt/openjdk@21/libexec/openjdk.jdk/Contents/Home
export ANDROID_HOME=~/Library/Android/sdk
./android/gradlew -p android :app:bundleRelease -PscoutVersionCode=1 -PscoutVersionName=2.0.0
```

The bundle is `scout/mobile/android/app/build/outputs/bundle/release/app-release.aab`.

### Step 3 on the Windows workstation (WSL Ubuntu 24.04)

1. One time: run `scout/mobile/android/scripts/setup-wsl-toolchain.sh`. It installs JDK 21, the command-line tools and the SDK packages at pinned versions (`scout/mobile/android/README.md`).
2. Copy the repository to a WSL folder, for example with `rsync` to `~/build/scout-android`. A build on `/mnt/c` is slow.
3. Put the keystore password from the password manager in the variable `SCOUT_ANDROID_KEYSTORE_PASSWORD`. Do not give it as an argument.
4. Run:

   ```sh
   scout/mobile/android/scripts/release-wsl.sh --keystore <path>/upload.jks --google-services <path>/google-services.json
   ```

   The default version code is the UTC time as `YYMMDDHH`. The default version name is `2.<YYYY.MMDD>`. Add `-PscoutVersionCode=<n>` or `-PscoutVersionName=<name>` to set them.
5. The script prints the paths of the signed `.aab` (Play) and the signed universal `.apk` (direct install), their SHA-256 values and the SHA-256 of the upload certificate.

A phone cannot update an app from the direct `.apk` (upload key) with a Play build (app signing key), or the reverse. Uninstall the app before you change the source.

## Step 4. Play Console: internal testing

1. In Play Console, select "Create app". Name: Scout Guide. Type: App. Free.
2. Accept the Play App Signing default. Google keeps the app signing key. Your key from step 1 is only the upload key.
3. Go to Test and release > Testing > Internal testing. Make a release. Upload `app-release.aab`.
4. Add a tester list with your Google account and your wife's Google account.
5. Copy the opt-in link ("Join on Android" / "Copy link").
6. Open the link on each Android phone. Accept the test. Install "Scout Guide" from the Play Store page.

The first internal release can take some minutes before the install link works. Internal testing has no review (`research/android-auto.md` Verification, claim 2).

## Step 5. App Links: assetlinks.json (with DL-01)

Android opens `https://app.scoutguide.net/l/...` and the other forms of PLAN.md section 7.5 in the app only after Android verifies the domain.

1. In Play Console, go to Test and release > App integrity > App signing.
2. Copy the SHA-256 fingerprint of the "App signing key certificate".
3. Also copy the SHA-256 fingerprint of the "Upload key certificate". It lets a local build pass the check.
4. Give both values to the DL-01 code (`scout/scout/api/wellknown.py`). The template is `scout/mobile/android/assetlinks.template.json`. The served file must look like this:

   ```json
   [
     {
       "relation": ["delegate_permission/common.handle_all_urls"],
       "target": {
         "namespace": "android_app",
         "package_name": "net.scoutguide.app",
         "sha256_cert_fingerprints": ["<app signing SHA-256>", "<upload SHA-256>"]
       }
     }
   ]
   ```

5. Deploy the app. Then check the file: `curl -sI https://app.scoutguide.net/.well-known/assetlinks.json` must show `200` and `content-type: application/json`. The URL must not redirect.
6. On the phone, ask Android to verify again. With USB debugging on:

   ```sh
   adb shell pm verify-app-links --re-verify net.scoutguide.app
   adb shell pm get-app-links net.scoutguide.app
   ```

   The output must show `app.scoutguide.net: verified`.

Without USB: Settings > Apps > Scout Guide > Open by default. Make sure that "Open supported links" is on and that `app.scoutguide.net` shows.

## Step 6. Acceptance tests on each phone

Do each test on the owner's phone and on the wife's phone. Write the results in `docs/rebuild/phase-6-record.md` with the phone model, the Android version and the app version code.

1. Install: the app installs from the internal testing link (step 4).
2. Log in with the password and the authenticator code. Close the app. Open it again. You must stay logged in.
3. Push:
   1. In the app, tap the button that enables notifications. Allow the notifications.
   2. Lock the phone.
   3. Send a test push from Scout: Settings > Devices and push > "Send a test push", after `scout/ops/runbooks/native-push.md` (the push hub sends FCM with `data.link` = an app path such as `/l/<id>`).
   4. The notification must show on the lock screen.
   5. Tap it. The app must open the listing of the link.
4. App Link:
   1. Send yourself a message with `https://app.scoutguide.net/l/<a real listing id>` (Messages or Gmail).
   2. Tap the link. The Scout app must open the listing. The browser must not open.
   3. Repeat with `https://app.scoutguide.net/map?c=40.76,-111.89,13`.
5. Link to another site: in a listing, tap "Open in Redfin". Chrome must open. The Scout app must stay on the listing.
6. Mail link: open a mail with a link to another site. Tap the link. Chrome must open.
7. Offline:
   1. Turn on airplane mode.
   2. Close the app (swipe it away) and open it again. The page "offline" must show.
   3. Turn off airplane mode. Within 30 seconds, the app must open again without a tap.
   4. Server down: on Unraid, stop the app container (`scout/ops/runbooks/deploy.md`). Keep the phone network on.
   5. Close the app and open it again. The page "offline" must show.
   6. Look at the page for 2 minutes. It must stay. It must not flash or load again and again.
   7. Start the app container again. Within 60 seconds, the app must open again without a tap.
   8. Open `https://app.scoutguide.net/l/0` in the app (a listing that does not exist, as an App Link). The "not found" page of the app must show, not the page "offline".
8. Resume:
   1. Open a listing. Move the map.
   2. Open another app for 10 minutes.
   3. Return to Scout. The same listing must show and you must stay logged in. The map must draw.
9. Restart after Android stops the app:
   1. In Developer options, turn on "Don't keep activities".
   2. Open a listing. Press Home. Open Scout again.
   3. The same listing must show.
   4. Old link: close the app (swipe it away). Tap an App Link to listing A (test 4). In the app, go to listing B.
   5. Press Home. Open Scout again from the app icon. Listing B must show, not listing A.
   6. Old push: close the app. Tap a test push for listing A (test 3). In the app, go to listing B. Press Home. Open Scout again. Listing B must show.
   7. Turn "Don't keep activities" off again.
10. Location: start "Drive with me". Allow the location for "While using the app". The 4 nearest listings must show.

## Step 7. FCM message format for the push hub

The push hub (MOB-01, M8b) sends this FCM HTTP v1 message to an Android token (`ops.push_subscription.platform = 'android'`):

```json
{
  "message": {
    "token": "<device token>",
    "notification": { "title": "New match", "body": "123 Main St, 450,000 USD" },
    "data": { "link": "/l/123" },
    "android": {
      "priority": "high",
      "notification": { "channel_id": "scout_alerts", "tag": "listing-123" }
    }
  }
}
```

- `data.link` is an app path, not a full URL. The shell script checks it (`scout/mobile/src/links.ts`, `safeAppPath`).
- `channel_id` is `scout_alerts` (alerts) or `scout_files` (File and AiR updates, kinds `file.*` and `air.*`). The app makes both channels. It deletes the old `scout_mail` channel.
- Do not send `notification.image`. The phone would load the image directly. A portal image must never show (CLAUDE.md section 8).
- A response `UNREGISTERED` or `404` means that the token is not valid. Delete the row.

## Step 8. Remove the old APK

Do this on each phone after step 6 passes.

1. Open Settings > Apps.
2. Find the old "Scout" app. Its package is `com.scout.app`. The new app is "Scout Guide" (`net.scoutguide.app`).
3. Tap Uninstall.

With USB debugging: `adb uninstall com.scout.app`. Then `adb shell pm list packages | grep scout` must show only `net.scoutguide.app`.

## Step 9. Recurring work (owner action 6.10)

- Upload a build to internal testing and open Play Console at least each 180 days. Google closes an inactive account (`research/android-auto.md` Verification, new fact 2).
- Increase `-PscoutVersionCode` for each upload.
- A web change needs no new build, because the shell loads the web app from the server. A new build is necessary only for a change in `scout/mobile/android`, the plugins or `scout/mobile/www`.

## Troubleshooting

| Problem | Action |
|---|---|
| A link opens Chrome, not the app | Step 5. Check `pm get-app-links`. Check that `assetlinks.json` has the app signing fingerprint from Play Console. |
| No push arrives | Check that `google-services.json` was in `app/` at build time. Check that the token row exists in `ops.push_subscription`. Check the battery settings of the app (no "Restricted" mode). |
| The build says "Release signing is not ready" | Step 1. Check the path and the four keys of the properties file. |
| The page "offline" stays although Safari or Chrome can open the app | The app server must be the version with the CORS header on `/healthz`. Check: `curl -si -H 'Origin: https://localhost' https://app.scoutguide.net/healthz` must show `access-control-allow-origin: https://localhost`. If the header is missing, deploy the app. |
| The app shows a white page | Connect the phone with USB. Open `chrome://inspect` on the Mac. Debug builds permit the inspector. |
