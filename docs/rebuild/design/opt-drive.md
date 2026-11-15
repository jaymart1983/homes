# OPT-DRIVE: background drive mode and CarPlay Live Activity (design note)

Status: optional part of PLAN.md section 13.9. Code skeleton built on 2026-11-14 behind switches that are off. Each part needs an owner yes and a real phone test before use.

Sources: PLAN.md section 10 items 2 and 6, `design/proposal-data-first.md` 10.5 and 10.6, `research/mobile.md` Q7 and Q8.

## 1. Goal

The foreground mode "Drive with me" (MOB-01) works only while the screen is on and Scout is visible. This part adds two functions for the iPhone shell (MOB-02):

1. **Background drive mode.** When the phone is locked, or a navigation app is visible, Scout continues to follow the position. A local notification tells the couple about a new nearby listing.
2. **Live Activity.** The Lock Screen and the Dynamic Island show the nearest listings. From iOS 26, CarPlay Dashboard shows the same Live Activity with no CarPlay app and no CarPlay entitlement (`research/mobile.md` Q8). In CarPlay the Live Activity is not interactive.

Not in scope:

- Android background mode. It has no design yet.
- A CarPlay app. No category fits (`research/mobile.md` Q8).
- A Home Screen widget.
- Live Activity updates through APNs push.

## 2. Switches

The mode is available only when each switch is on. Each switch is off by default.

| Switch | Where | Who sets it |
|---|---|---|
| Build switch | `VITE_SCOUT_DRIVE_BACKGROUND=1` in the web build | Owner, after the owner yes |
| Native switch | Info.plist `ScoutDriveBackgroundEnabled` | Owner, in the iPhone build |
| Native fallback | Info.plist `ScoutDriveNativeFallbackEnabled` | Owner, after AA-01 and the test of section 6 |
| Person switch | Settings card "Drive with me in the background" | Each person, on each phone |
| Live Activity | Second check box of the same card | Each person, on each phone |

With the build switch off, the Settings card is not shown and the web code never calls the plugin. In the browser and in the PWA, `nativeDrive()` returns null, so the mode is not available.

## 3. Parts

| Part | Path | Tested |
|---|---|---|
| Nearest listings, alert rules, texts | `scout/web/src/lib/drive-background/geo.ts`, `rules.ts`, `activity.ts` | Node unit tests in `scout/web/unit/drive-background/` (CI `web-unit.sh`) |
| Controller | `scout/web/src/lib/drive-background/controller.ts` | Unit tests with a fake plugin |
| Bridge to the plugin | `scout/web/src/lib/drive-background/bridge.ts` | Unit tests |
| Switches | `scout/web/src/lib/drive-background/switch.ts` | Unit tests (build switch) |
| Entry point for MOB-01 | `scout/web/src/lib/drive-background/index.ts` | svelte-check only |
| Settings card | `scout/web/src/lib/drive-background/DriveBackgroundSettings.svelte`, mounted in `routes/settings/+page.svelte` | svelte-check and build |
| Plugin, Live Activity, fallback | `scout/mobile/optional/drive-live-activity/` | Swift parse and rule parity on a Mac (`check.sh`). No iOS build. |

## 4. Flow

1. The person taps Drive in the foreground mode (MOB-01). MOB-01 calls `createBackgroundDrive()`. A null result means that a switch is off. Then only the foreground mode runs.
2. MOB-01 calls `controller.start(shownIds, position)` in the same tap. iOS starts a background location session only from the foreground.
3. The plugin starts `CLLocationManager` with `allowsBackgroundLocationUpdates`, a `CLBackgroundActivitySession` (iOS 17) and the blue location indicator. It starts the Live Activity when the person selected it.
4. The plugin sends each position to the web code as a `position` event.
5. For each position, the web controller does these steps. It sends no server request.
   1. Ignore a position that is older than 30 seconds (estimate). Only the ack goes. iOS can queue the events of a suspended web view and send them later.
   2. Find the 4 nearest eligible listings in the loaded GeoJSON.
   3. When the page is visible, mark the listings on the cards as seen. Call `markSeen` for each new ID, so the native gate also knows them.
   4. When the page is not visible, ask the alert gate for one listing and call `notify`.
   5. Make the Live Activity state. Call `updateActivity` when the state changed and 15 seconds passed.
   6. Call `ack`.
6. The person taps Stop. The controller stops the session and ends the Live Activity.
   When the native start is not complete, the controller waits for it. Then it stops the session.
7. The plugin holds the one alert gate of the session. `start` gives it the shown IDs. `notify` of the web code goes through it, and the fallback uses it.
   Thus the two paths share the seen set, the alert count and the interval. `notify` resolves with no notice when the gate stops it.

## 5. Alert rules

These rules are the same in `rules.ts` and `ScoutDriveRules.swift`. The values marked "estimate" need the test drive.

| Rule | Value |
|---|---|
| Eligible listing | `in_band` is not false, not a builder plan, status `active` or `unknown` (or no status) |
| Nearest list | 4 listings inside 5 km (radius is an estimate) |
| Alert radius | 800 m (estimate) |
| Alert for | A listing with a mark only ("new" or "price change"). Option "any" exists in code. |
| "New" mark | Server value `drive_mark`, else a `list_date` in the last 7 days (estimate) |
| One alert for each listing | Yes, in one drive session |
| Listings on the screen at the start | No alert |
| Listings on the cards while the page is visible | No alert |
| Position age | Ignore a position older than 30 seconds (estimate) |
| Alert state of the web path and the fallback | One gate on the native side. The web alert interval has a 5 second tolerance for the bridge delay (estimate). |
| Time between alerts | 60 seconds or more (from the Android Auto design, estimate) |
| Alerts in one session | 30 or fewer (estimate) |
| Position accuracy | Ignore a position worse than 200 m (estimate) |
| Notification tap | Opens `/l/<id>` (PLAN.md section 7.5) |
| Live Activity size | 3 items or fewer, 24 characters or fewer for each text, JSON under 1 KB (Apple limit 4 KB) |
| Live Activity updates | Only a changed state, 15 seconds or more between updates (estimate) |

## 6. Open question: does the web code run in the background?

The sources do not agree (design 10.5, `research/mobile.md` Q7). An Apple engineer said that JavaScript in a `WKWebView` stops when iOS suspends the app. An active location session can keep the app from suspension.

The skeleton handles both results:

- The web controller calls `ack` for each position.
- When no ack comes for 20 seconds in the background, the plugin does the work itself. It calls `GET /api/near` after each 250 m of movement and applies the Swift copy of the rules.
- The fallback runs only when `ScoutDriveNativeFallbackEnabled` is true. It needs AA-01: the endpoint `GET /api/near` and a `near:read` device token in the Keychain (service `net.scoutguide.app`, account `near-read`).

The test drive of the runbook records which result is true. If the web code runs, keep the fallback switch off.

## 7. Assumed contract of GET /api/near (align with AA-01)

AA-01 owns the endpoint. The Swift client assumes this response:

```json
{"items": [{"id": 123, "distance_m": 412.5, "list_price": 625000, "beds": 3, "baths": 2,
            "sqft": 1850, "address_line": "123 Main St", "city": "Lehi", "drive_mark": "new"}]}
```

Query: `lat`, `lon`, `layers=listings`, `limit=4`. Header: `Authorization: Bearer <near:read token>`. If AA-01 uses other names, change `ScoutNearListing.CodingKeys` and the parity check.

## 8. Safety and privacy

- A passenger operates the phone (PLAN.md section 10 item 2). The owner reads the Utah and Idaho phone-use statutes before the first drive.
- No position leaves the phone in the main path. The fallback sends one position to the Scout app origin each 250 m or more. It sends no position to another host.
- No photo, no portal request and no scrape in either path.
- The notification and the Live Activity show plain text only.
- The blue location indicator shows while the mode runs.
