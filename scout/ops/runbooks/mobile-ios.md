# Runbook: iPhone shell (MOB-02, owner actions 6.1 to 6.4 and 6.10)

The owner does each step in this runbook. An agent does not sign, upload or install the app. An agent does not hold the APNs key.

## 1. What exists in the repository

- `scout/mobile/` holds the Capacitor 8.6.0 project. `scout/mobile/README.md` describes the parts.
- `scout/mobile/ios/App/App.xcodeproj` is the Xcode project. Bundle ID: `net.scoutguide.app`. Display name: Scout Guide.
- The app loads `https://app.scoutguide.net`. Without a network it shows a local error page and opens the app again when the server answers.
  The app shows the same page when the network works but the server or the tunnel is down (HTTP status 500 or more).
- Capabilities in `App/App.entitlements`: Push Notifications (`aps-environment`) and Associated Domains (`applinks:app.scoutguide.net`).
- The Team ID is not in the repository. You set it in Xcode (step 3.4).

## 2. Safety rules

1. Do not paste the APNs key (`.p8`), the Key ID with the key, or an App Store Connect password in a chat, a ticket, a commit or a note.
2. Store the `.p8` file only as a worker file secret (PLAN.md owner action 6.4).
3. Do not commit the `DEVELOPMENT_TEAM` line that Xcode adds to the project file. The Team ID is not a secret, but the repository keeps no account data. A CI test fails if the line is in the repository.
4. Use only TestFlight internal testing. Do not invite external testers. External testers need a beta review.

## 3. One-time setup

### 3.1 Apple Developer Program (owner action 6.1)

1. Enroll at <https://developer.apple.com/programs/> (99 USD each year). The check can take some days.
2. Write down the Team ID (Membership details, 10 characters).

### 3.2 Xcode (owner action 6.2)

1. Install Xcode 26 or later from the App Store. Open it one time and accept the license.
2. Run `sudo xcode-select -s /Applications/Xcode.app/Contents/Developer` in Terminal.
3. Check: `xcodebuild -version` shows Xcode 26 or later.

### 3.3 App ID and APNs key (owner action 6.4)

1. Open Certificates, Identifiers and Profiles > Identifiers. Add an App ID with the bundle ID `net.scoutguide.app`.
2. Turn on the capabilities **Push Notifications** and **Associated Domains**.
3. Open Keys. Add one key with **Apple Push Notifications service (APNs)**. Download the `.p8` file one time.
4. Write down the Key ID. Store the `.p8` file as a worker file secret. The push sender (M8b) reads it with the Key ID and the Team ID.

### 3.4 Open and sign the project

1. In Terminal: `cd scout/mobile && npm ci && npm run sync:ios`.
2. Open `scout/mobile/ios/App/App.xcodeproj` in Xcode.
3. Wait until Xcode resolves the Swift packages (Capacitor 8.6.0 from `ionic-team/capacitor-swift-pm`).
4. Select the target **App** > Signing and Capabilities. Select your team. Keep "Automatically manage signing" on.
5. Check that Xcode shows the capabilities Push Notifications and Associated Domains with no error.
6. Give the lead agent the file `App.xcodeproj/project.xcworkspace/xcshareddata/swiftpm/Package.resolved`. It pins the package commit. Do not give the project file with your team.

### 3.5 Universal link file (with DL-01)

The app server makes the file. The route is `/.well-known/apple-app-site-association` (`scout/scout/api/wellknown.py`).
The route reads only the setting `SCOUT_IOS_APP_IDS`. The repository holds no other copy of the file.

1. In `/mnt/user/appdata/scout/env/app.env` on Unraid, set `SCOUT_IOS_APP_IDS=<Team ID>.net.scoutguide.app`.
   Use the Team ID of step 3.1 (10 characters, capital letters and digits). Runbook `deep-links.md` section 3 gives the same step.
2. Deploy the app (runbook `deploy.md`).
3. Check from the Mac: `curl -si https://app.scoutguide.net/.well-known/apple-app-site-association`.
4. Expect HTTP 200, `content-type: application/json` and no redirect.
5. Expect this entry in the body: `"appIDs":["<Team ID>.net.scoutguide.app"]`.
   If the body is `{"applinks":{"details":[]}}`, the setting is empty or not valid. Universal links then open Safari. Do step 1 again.
6. Apple loads the file through its CDN. A change can take up to 24 hours to reach the phones.

### 3.6 App Store Connect and the internal tester (owner action 6.3)

1. In App Store Connect, add a new app: platform iOS, name Scout Guide, bundle ID `net.scoutguide.app`, SKU `scout-guide`.
2. Users and Access: add your wife's Apple Account as a user with the role Developer or Marketing.
3. After she accepts, open TestFlight > Internal Testing. Make a group "Family". Add both of you.

## 4. Each new build (owner action 6.10, each 80 days or less)

1. `cd scout/mobile && npm ci && npm run sync:ios`.
2. `node scripts/ios-build-number.mjs`. The build number becomes today's date (`YYYYMMDDNN`). The 60-day reminder uses this date.
3. In Xcode: select "Any iOS Device (arm64)". Then Product > Archive.
4. In the Organizer: Distribute App > TestFlight Internal Only > Upload.
5. In App Store Connect > TestFlight: wait until the build shows "Ready to Test". Add the build to the group "Family".
6. On each iPhone: open TestFlight and install the build.
7. Give the changed `project.pbxproj` build number to the lead agent for a commit. Do not include your team change.

## 5. Day-60 reminder

A TestFlight build stops on day 90. The PWA at `https://app.scoutguide.net` continues to work.

| Where | Who sees it | What |
|---|---|---|
| System alert in Scout | Each admin, in the browser and in the apps | One alert at day 60, one at day 80 and one at day 90: "The iPhone build stops on <date>". The worker writes it one time each day (`scout/scout/jobs/build_reminder.py`). |
| Bar in the iPhone app | The person who opens the iPhone app | From day 60, one time each day: "Build stops on <date>". |

- When you see the alert or the bar, do section 4.
- The worker reads the build date from the push device of the iPhone (Settings > Devices and push, label "iPhone app 1.0 (YYYYMMDDNN)").
  The worker sees a build only after one iPhone enabled notifications with that build (test T2). Without that, no alert comes.
- The newest build on an iPhone counts. After each phone has the new build, no more alerts come for the old build.
- Optional: add a calendar event for day 60 after each upload.

## 6. Device tests (MOB-02 acceptance checks)

Do these tests on your wife's iPhone with the TestFlight build. Write each result in the table of section 7.

| # | Test | Steps | Pass when |
|---|---|---|---|
| T1 | TestFlight install | Install the build from TestFlight. Open it. Log in. | The map shows. The login stays after you close and open the app. |
| T2 | APNs push, phone locked | In the app, tap "Enable notifications" (Settings). Allow. Lock the phone. Send a test push: Settings > Devices and push > "Send a test push" (after `native-push.md`). | The notification shows on the lock screen. A tap opens the linked view. |
| T3 | Universal link | Send yourself a message with `https://app.scoutguide.net/l/<an id>`. Tap it in Messages. | The app opens (not Safari) on that listing. Test also with the app closed. |
| T4 | Link in mail | Open a mail in the Scout mail view. Tap a link to another site. | Safari opens with the link. The mail view stays in the app. |
| T5 | Map after the background | Open the map. Use another app for 15 minutes or more. Return. | The map shows tiles and listings. Pan and zoom work. |
| T6 | Offline | Turn on Airplane Mode. Close the app. Open it. | The page "Scout Guide cannot reach the server" shows. |
| T6b | Server stopped, network on | Keep the network on. On Unraid, stop the app container (`docker compose stop app`). Open a view in the app, or close the app and open it. | The page "Scout Guide cannot reach the server" shows. No Cloudflare error page shows. The page stays while the server is down. |
| T7 | Recovery | Turn off Airplane Mode while the error page shows. | The app opens again in 30 seconds or less, on the last view. |
| T7b | Recovery after T6b | Start the app container again while the error page shows. | The app opens again in 60 seconds or less, on the last view. |
| T8 | Resume | Open a listing. Press the Home button. Wait 10 minutes. Open the app. | The same listing shows. No new login. |
| T9 | Restart | Open a listing. Close the app from the app switcher. Open it. | The same listing shows (12 hours or less). No new login. |
| T10 | Logout and the other person | After T2: in Settings, tap "Log out". Log in as the other person. Press the Home button and open the app again. Send a test push as each person. | Settings > Devices and push of the first person does not list this iPhone. The phone shows only the test push of the person who is logged in. |

## 7. Results and the `server.url` decision

| Test | Date | iOS version | Result | Note |
|---|---|---|---|---|
| T1 | | | | |
| T2 | | | | |
| T3 | | | | |
| T4 | | | | |
| T5 | | | | |
| T6 | | | | |
| T6b | | | | |
| T7 | | | | |
| T7b | | | | |
| T8 | | | | |
| T9 | | | | |
| T10 | | | | |

Decision rule (PLAN.md section 10 item 3):

1. If T5 to T9 pass (T6b and T7b included): keep `server.url`. Write "server.url kept" with the date in `scout/mobile/README.md`.
2. If T6, T6b, T7 or T7b fails: tell the lead agent. The fallback is the bundled build (`SCOUT_SHELL_MODE=bundled`). The fallback needs web changes first (see the README).
3. If only T5 fails: tell the lead agent. The map must listen to the `scout:resume` event (contract `scout/contracts/mobile-shell.json`).

## 8. If something fails

| Symptom | Check |
|---|---|
| Xcode: "No profiles for net.scoutguide.app" | Step 3.3. The App ID must exist with Push Notifications and Associated Domains. |
| No push token | The iPhone must allow notifications for Scout Guide. The App ID must have Push Notifications. |
| Universal link opens Safari | Step 3.5, items 3 to 5. The body must hold your app ID. A long press on the link and "Open in Scout Guide" also resets the choice. |
| Links, push taps or the reminder do nothing | Run `npm run sync:ios` again. The file `public/scout-shell.js` must exist in the app. The Xcode log shows "Scout shell: public/scout-shell.js is missing" if not. |
| Error page at start with a network | Open `https://app.scoutguide.net/healthz` in Safari. If Safari also fails or shows a Cloudflare error, the server or the tunnel is down. |
| Error page stays, but Safari shows `{"status":"ok"}` | The server must run a version with the `/healthz` CORS header for the app. Deploy the app (runbook `deploy.md`). Check: `curl -si -H 'Origin: capacitor://localhost' https://app.scoutguide.net/healthz` shows `access-control-allow-origin: capacitor://localhost`. |
| No alert at day 60 | Section 5. One iPhone must have notifications on with the current build. Check Settings > Devices and push for the label "iPhone app 1.0 (YYYYMMDDNN)". The worker must run. |
| The build stops after 90 days | Section 4. Upload a new build. Use the PWA until then. |
