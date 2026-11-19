# Scout Guide phone shells (Capacitor)

PLAN.md section 10 item 3. Work packages MOB-02 (iPhone, `ios/`) and MOB-03 (Android, `android/`).
The shell is a thin native app. It loads the web app from `https://app.scoutguide.net`. The web app stays the product.

## Capacitor version decision (MOB-02, 2026-11-14)

- Decision: Capacitor **8.6.0**. Plugins: `@capacitor/app` 8.1.2, `@capacitor/push-notifications` 8.1.3.
- Reason: Capacitor 9 has only a release candidate (`9.0.0-rc.0`, 2026-11-12). The plan permits 9 only as a stable release that is 14 days old or more.
- 8.6.0 (2026-10-28) is the newest stable 8.x release that is 14 days old or more on 2026-11-14.
- Change to 9 only when a stable 9 release is 14 days old. Use Dependabot or `npm install --save-exact --before=<date>`.

## How the shell works

| Part | File | What it does |
|---|---|---|
| Config | `capacitor.config.ts` | `server.url` = app origin, `server.errorPath` = `offline.html`, user agent mark `ScoutShell/1` |
| Error page | `www/offline.html`, `src/offline.ts` | Shows when the app origin does not load. Checks `/healthz` with a CORS request and back-off (2, 4, 8, 15, 30 s), on the `online` event and on return to the foreground. Only a 2xx answer of the app server counts. Then opens the app again. Deploy the app server with the `/healthz` CORS header before you install a shell with this page. |
| Shell script | `src/shell.ts` (built to `www/scout-shell.js`) | The iPhone shell adds it to each app page (`WKUserScript`). It connects the native plugins to the web app. |
| HTTP 5xx | `ios/App/App/ScoutNavigationProxy.swift`, `ScoutLinkPolicy.showsErrorPage` | When the app host answers the main frame with a status of 500 or more (server or tunnel down, network on), the shell shows the error page. Android: `ShellRules.showsErrorPage`. |
| Links | `src/links.ts`, `ios/App/App/ScoutLinkPolicy.swift` | Same rules on both sides. Links to other hosts open in Safari. Mail frame links to the app open the view in the main frame. |
| Universal links | `scout/scout/api/wellknown.py` (DL-01) | The server makes the AASA document from the setting `SCOUT_IOS_APP_IDS`. `LINK_PATTERNS` there is the source of truth. The shell holds no copy. A test compares it with `DEEP_LINK_FORMS`. |
| Push | `src/push.ts`, `ios/App/App/AppDelegate.swift` | APNs registration. The token goes to `POST /api/push/subscriptions`. A tap opens `data.link`. The shell sends the token again when an other person logs in. `window.scoutShell.disablePush()` removes the target before a logout. |
| Push and badge | `src/push.ts`, `ios/App/App/ScoutShellPlugin.swift` (`setBadge`), `android/.../BadgePush.java`, `scout/scout/jobs/push_native.py` | The badge is the unread notification count of the Profile button (`GET /api/notifications?unread=1`). The shell sets it at each start and resume. The count 0 removes the File and AiR notifications. Owner steps: `scout/ops/runbooks/native-push.md`. |
| Resume | `src/resume.ts` | Event `scout:resume`. After iOS stops the app, the next start opens the last view (12 hours or less). |
| Reminder | `src/reminder.ts`, `scripts/ios-build-number.mjs`, `scout/scout/jobs/build_reminder.py` | Build number `YYYYMMDDNN`. From day 60 the app shows the bar "Build stops on <date>" one time each day. The worker writes a system alert for the admins at day 60, 80 and 90. It reads the build from the device label of the push target. |
| Native glue | `ios/App/App/ScoutBridgeViewController.swift`, `ScoutShellPlugin.swift` | Adds the shell script, the link policy plugin and the navigation proxy. |

The interfaces with the web app and the API are in `scout/contracts/mobile-shell.json`.

## Commands

| Command | What it does |
|---|---|
| `npm ci` | Install from the lock file. |
| `npm run build:shell` | Build `www/scout-shell.js` and `www/offline.js`. |
| `npm run typecheck` | TypeScript check. |
| `npm test` | Shell tests (node --test). No network. |
| `tests/swift/run.sh` | Swift link policy tests with `swiftc`. Xcode is not necessary. With `CI=true` the script fails when it cannot run the tests. With `SCOUT_SWIFT_IMAGE` it runs them in that Docker image. |
| `tests/swift/run-webkit.sh` | Mac only: tests the navigation proxy with a real `WKWebView` and a local test server on 127.0.0.1 (port `MOBILE_TEST_PORT`, default 56101). |
| `npm run sync:ios` | Build the scripts, then copy `www/` and the plugins into `ios/`. Run it before each Xcode build. |
| `node scripts/ios-build-number.mjs` | Set the build number to today (`YYYYMMDDNN`). Run it before each TestFlight archive. |
| `scout/ops/ci/mobile.sh` | The CI job. It runs all checks above. |

## Bundled-build fallback

`SCOUT_SHELL_MODE=bundled npx cap sync ios` makes a shell with the SPA files inside (`../web/build`).
This mode is **not ready**. The web app calls `/api/...` with a relative path. In the bundled mode that path goes to `capacitor://localhost`.
The fallback needs an API base URL in `scout/web/src/lib/api.ts` and a cookie test with `CapacitorHttp`. Use it only if the device tests of the runbook fail for `server.url`.

## Owner steps

See `scout/ops/runbooks/mobile-ios.md`. No signing, no TestFlight upload and no device test ran in MOB-02 (owner actions 6.1 to 6.4 are not done).
