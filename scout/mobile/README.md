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
| Error page | `www/offline.html`, `src/offline.ts` | Shows when the app origin does not load. Checks `/healthz` with back-off (2, 4, 8, 15, 30 s), on the `online` event and on return to the foreground. Then opens the app again. |
| Shell script | `src/shell.ts` (built to `www/scout-shell.js`) | The iPhone shell adds it to each app page (`WKUserScript`). It connects the native plugins to the web app. |
| Links | `src/links.ts`, `ios/App/App/ScoutLinkPolicy.swift` | Same rules on both sides. Links to other hosts open in Safari. Mail frame links to the app open the view in the main frame. |
| Push | `src/push.ts`, `ios/App/App/AppDelegate.swift` | APNs registration. The token goes to `POST /api/push/subscriptions`. A tap opens `data.link`. |
| Mail push and badge (M8b) | `src/push.ts`, `ios/App/App/ScoutShellPlugin.swift` (`setBadge`), `android/.../MailPush.java`, `scout/scout/jobs/push_native.py` | The worker sends APNs and FCM messages with the count of unread Inbox threads. The shell sets the badge at each start and resume. The count 0 removes the mail notifications. Owner steps: `scout/ops/runbooks/native-push.md`. |
| Resume | `src/resume.ts` | Event `scout:resume`. After iOS stops the app, the next start opens the last view (12 hours or less). |
| Reminder | `src/reminder.ts`, `scripts/ios-build-number.mjs` | Build number `YYYYMMDDNN`. From day 60 the app shows a reminder bar one time each day. |
| Native glue | `ios/App/App/ScoutBridgeViewController.swift`, `ScoutShellPlugin.swift` | Adds the shell script and the link policy plugin. |

The interfaces with the web app and the API are in `scout/contracts/mobile-shell.json`.

## Commands

| Command | What it does |
|---|---|
| `npm ci` | Install from the lock file. |
| `npm run build:shell` | Build `www/scout-shell.js` and `www/offline.js`. |
| `npm run typecheck` | TypeScript check. |
| `npm test` | Shell tests (node --test). No network. |
| `tests/swift/run.sh` | Swift link policy tests with `swiftc`. Xcode is not necessary. |
| `npm run sync:ios` | Build the scripts, then copy `www/` and the plugins into `ios/`. Run it before each Xcode build. |
| `node scripts/ios-build-number.mjs` | Set the build number to today (`YYYYMMDDNN`). Run it before each TestFlight archive. |
| `scout/ops/ci/mobile.sh` | The CI job. It runs all checks above. |

## Bundled-build fallback

`SCOUT_SHELL_MODE=bundled npx cap sync ios` makes a shell with the SPA files inside (`../web/build`).
This mode is **not ready**. The web app calls `/api/...` with a relative path. In the bundled mode that path goes to `capacitor://localhost`.
The fallback needs an API base URL in `scout/web/src/lib/api.ts` and a cookie test with `CapacitorHttp`. Use it only if the device tests of the runbook fail for `server.url`.

## Owner steps

See `scout/ops/runbooks/mobile-ios.md`. No signing, no TestFlight upload and no device test ran in MOB-02 (owner actions 6.1 to 6.4 are not done).
