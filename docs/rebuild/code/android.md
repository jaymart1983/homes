# Code analysis: Android app

- Date: 2026-11-14
- Repository: `/Users/jason/Downloads/Code/scout-guide`
- Part: Android app (`scout/android`), and the "drive with me" code in the SPA and the backend
- Scope: analysis only. This report changes no source code.

## 1. Summary

1. The Android app is a thin shell. One activity shows the server SPA in a WebView. A UI change needs no new APK.
2. The shell adds three native functions: a push service, a GPS leg-relay service and one Android Auto notification.
3. Only the push service runs in practice. The leg-relay and the Android Auto notification have no start point in the SPA.
4. The Android Auto integration is one notification. The app has no car screen, no `CarAppService` and no app category.
5. The Android Auto notification cannot work as written. The Car App Library rejects the intent, and the caller hides the exception.
6. "Drive with me" (Window Shop) is web code only. It runs in the WebView. It does not call `/listings/near`.
7. Window Shop needs three things from the phone: a fresh location, a screen that stays on, and a data connection. The shell gives a weak location and no screen lock.
8. Push depends on a WebSocket that has no authentication. The native HTTP calls send no session. A correct server breaks the current push.
9. The push design cannot move to an iPhone. It also conflicts with the Android 15 rules for a new target SDK.
10. The released APK is a debug build. The signing passwords are in the Gradle file. The keystore is not in the repository.
11. The source is ahead of the released APK. APK 1.5 still has the old host name as its default.
12. No code in this part makes a scrape request. One tap in Window Shop starts a scraper page load from the home IP address, through the backend.

## 2. Files in this part

| File | Lines | Content |
|---|---|---|
| `scout/android/README.md` | 33 | Notes for the first scaffold. The text is out of date. |
| `scout/android/app/build.gradle.kts` | 78 | Module build: SDK levels, version, signing, dependencies |
| `scout/android/app/src/main/AndroidManifest.xml` | 67 | Permissions, one activity, two services, one receiver, Android Auto metadata |
| `.../com/scout/app/MainActivity.kt` | 569 | WebView shell, native bottom bar, error overlay, settings dialog, JS bridge |
| `.../com/scout/nav/PushService.kt` | 450 | Foreground service with a WebSocket. It raises notifications. |
| `.../com/scout/nav/LegRelayService.kt` | 146 | Foreground GPS service for the route planner. It detects arrival at a stop. |
| `.../com/scout/nav/CarAdvanceNotifier.kt` | 106 | The "next stop" notification with the Android Auto extension |
| `.../com/scout/nav/BackendClient.kt` | 67 | OkHttp client for the route and relay endpoints |
| `.../com/scout/nav/MapNavProvider.kt` | 71 | Interface and an empty Google Navigation SDK adapter |
| `.../com/scout/nav/NavHandoff.kt` | 38 | Intent that starts Google Maps navigation to one point |
| `.../com/scout/nav/ItineraryModels.kt` | 64 | Kotlin models for the route JSON |
| `.../com/scout/nav/BootReceiver.kt` | 18 | Starts the push service after a reboot |

Related files that I read:

| File | Reason |
|---|---|
| `scout/android/app/src/main/res/xml/automotive_app_desc.xml` | Android Auto capability declaration |
| `scout/android/build.gradle.kts`, `settings.gradle.kts`, `gradle.properties`, `gradle/wrapper/gradle-wrapper.properties` | Tool versions |
| `scout/android/app-build.gradle.kts` | Old dependency snippet |
| `scout/backend/app/web/app.js`, `index.html`, `style.css`, `version.json` | Window Shop, location code, version badge |
| `scout/backend/app/routers/listings.py`, `meta.py`, `activity.py`, `scout/backend/app/main.py`, `notifications.py` | Endpoints that the phone uses |
| `scout/backend/app/web/scout-1.5.apk` | The released binary. I read its manifest data and its strings. |

## 3. Components, quality and verdicts

| # | Component | Location | Purpose | Quality | Verdict |
|---|---|---|---|---|---|
| 1 | WebView shell | `MainActivity.kt:104-212`, `:230-354` | Show the SPA. Show a native bar and an error screen when the page fails. | fair | rewrite |
| 2 | Link and deep-link rules | `MainActivity.kt:209-228`, `:373-405` | Open a notification target in the SPA. Send other links to other apps. | fair | refactor |
| 3 | Native settings dialog | `MainActivity.kt:409-466` | Change the backend URL. Send a test notification. Show the version. | fair | drop |
| 4 | JS bridge `ScoutNative` | `MainActivity.kt:507-565` | Give the SPA a location, a Maps handoff and a relay start | poor | rewrite |
| 5 | Push service | `PushService.kt` | Hold a WebSocket to the backend. Raise a notification for each alert. | fair | drop |
| 6 | Boot receiver | `BootReceiver.kt` | Start the push service after a reboot | good | drop |
| 7 | Leg-relay service | `LegRelayService.kt` | Watch GPS on a planned route. Report arrival. Ask for the next stop. | poor | drop |
| 8 | Android Auto notification | `CarAdvanceNotifier.kt` | Show "next stop" on the phone and on the car screen | poor | drop |
| 9 | Backend client | `BackendClient.kt` | Call `/route/most-houses`, `/relay/arrived`, `/ws/activity` | poor | drop |
| 10 | Route models | `ItineraryModels.kt` | Data classes for the route JSON | fair | drop |
| 11 | Maps handoff | `NavHandoff.kt` | Start Google Maps navigation to one point | good | refactor |
| 12 | Map provider interface | `MapNavProvider.kt` | Plan for in-app navigation. The adapter is empty. | poor | drop |
| 13 | Manifest and Android Auto declaration | `AndroidManifest.xml`, `automotive_app_desc.xml` | Permissions and components | fair | rewrite |
| 14 | Build and signing | `app/build.gradle.kts`, root Gradle files | Build the APK and sign it | poor | rewrite |
| 15 | README | `scout/android/README.md` | Scaffold notes | poor | rewrite |
| 16 | Window Shop (related) | `app.js:1587-1696`, `index.html:131`, `:148-152`, `style.css:544-570` | "Drive with me": follow GPS and show the four nearest listings | fair | rewrite |
| 17 | `/listings/near` (related) | `routers/listings.py:94-138` | Nearest listings to a point | fair | refactor |

Section 11 gives the reasons.

## 4. How each component works

### 4.1 WebView shell (`MainActivity.kt`)

- The activity builds its layout in code (lines 108-133). The layout has a WebView, an error overlay and a bottom bar.
- The WebView loads `<base URL>/ui/` (lines 86, 211). The base URL comes from `SharedPreferences`. The default is in the source (line 62).
- The WebView permits JavaScript, DOM storage, geolocation, media without a gesture, and mixed content (lines 135-147).
- The bottom bar shows a status dot, a Settings button and a Reload button (lines 234-261). It does not depend on the page.
- A main-frame load error shows a native overlay with Retry and Open Settings (lines 159-171, 281-319).
- The Back key goes back in the WebView history, or closes the app (lines 195-199).
- The session is a cookie (`scout_session`, 30 days). The WebView cookie store holds it. The shell has no code for it.
- The SPA files get a `no-cache` header from the backend (`main.py`, `_ui_no_cache`). So the WebView reads new UI code at each start.

### 4.2 Link and deep-link rules

- A notification tap starts the activity with a `deeplink` extra. The activity loads `<base URL>/ui/#<deeplink>` (lines 209-228).
- The SPA reads the hash and opens a tab or a modal (`app.js:1359`, `routeHash`).
- `handleExternal` sends these links to other apps: `google.navigation`, `geo`, `tel`, `mailto`, `sms`, and each other host (lines 373-400).
- The host test is a substring test (line 387). Section 8.1 gives the defect.

### 4.3 JS bridge `ScoutNative` (`MainActivity.kt:507-565`)

| Method | Function | Caller in the SPA |
|---|---|---|
| `geo()` | Return the last known location as JSON | `app.js:1011` (`nativeGeo`) |
| `navigateTo(lat, lng)` | Start Google Maps navigation | None |
| `startRelay(itineraryJson)` | Start the leg-relay service | None |

- `geo()` reads `LocationManager.getLastKnownLocation` for each provider (lines 552-560). It selects the position with the smallest accuracy radius.
- `geo()` does not request a new position. It does not check the age of the position.
- A search of `scout/backend/app` finds `ScoutNative` in one line only (`app.js:1011`).

### 4.4 Push service (`PushService.kt`, `BootReceiver.kt`)

1. The activity starts the service when the app has the notification permission (`MainActivity.kt:356-361`). The boot receiver starts it after a reboot.
2. The service runs in the foreground with type `dataSync`. It shows a permanent "Scout connected" notification (lines 420-440).
3. It opens a WebSocket to `<base URL>/ws/activity` (lines 232-251). OkHttp sends a ping each 30 seconds (line 170).
4. On each connection it calls `GET /notifications?since_id=<last id>` and shows the missed alerts (lines 351-377).
5. For each `alert` message it shows a high-importance notification (lines 309-348).
6. A tap opens the SPA at `data.link`. For a CAPTCHA alert, a tap opens `data.novnc_url` in the browser (lines 321-328).
7. On a failure it connects again. The delay doubles from 2 seconds to a maximum of 60 seconds (lines 290-295).
8. It reports each socket event to `POST /push-debug` (lines 192-207).

Facts about the design:

- The service does not use FCM. The comment says that it replaces the ntfy phone app (lines 30-33).
- The service sends no cookie and no token. Section 8.1 gives the result.
- The service ignores `advance` messages (lines 299-306).

### 4.5 Leg-relay (`LegRelayService.kt`, `BackendClient.kt`, `ItineraryModels.kt`)

Design intent, from the code and the README:

1. The SPA plans a route and calls `ScoutNative.startRelay` with the itinerary JSON.
2. The service starts Google Maps navigation to the first stop (line 81).
3. The service reads the fused location each 4 seconds or each 15 m, with high accuracy (lines 113-116).
4. Inside 120 m of the stop, it calls `POST /relay/arrived` (lines 85-106).
5. The backend returns the next stop. The service shows the Android Auto notification.
6. A tap on "Navigate" starts Google Maps for the next stop.

Actual state:

- No code calls `startRelay`. The service never starts.
- The itinerary lives in a memory object (`RelayHolder`, lines 144-146). A process stop loses it.
- The owner decided to remove the route planner. This component has no function in the target.

### 4.6 Maps handoff (`NavHandoff.kt`)

- It builds an intent with the URI `google.navigation:q=<lat>,<lng>&mode=d` and the package `com.google.android.apps.maps`.
- Google Maps then shows the route. When the phone has a connection to a car, Google Maps shows it on the car screen.
- The code is 38 lines and it is correct. It has no check for a phone without Google Maps (line 27).

### 4.7 Map provider interface (`MapNavProvider.kt`)

- The file defines an interface for in-app navigation. The only adapter is `GoogleNavProvider`.
- Each adapter method is a TODO. `startInAppNavigation` throws `NotImplementedError` (line 54).
- No other file refers to the interface or the adapter.

## 5. Android Auto integration in detail

### 5.1 What the code has

| Item | Value | Location |
|---|---|---|
| Car App Library | `androidx.car.app:app:1.4.0` and `androidx.car.app:app-projected:1.4.0` | `app/build.gradle.kts:63-64` |
| Library age | 1.4.0 has the release date 2024-05-29. The stable release is 1.7.0 (2025-07-16). 1.8.0-rc01 exists. | AndroidX release page |
| Car metadata | `com.google.android.gms.car.application` points to `@xml/automotive_app_desc` | `AndroidManifest.xml:41-43` |
| Declared capability | `<uses name="notification" />` only. The `template` line is a comment. | `automotive_app_desc.xml:6-7` |
| `CarAppService` | None | `AndroidManifest.xml` |
| App category | None. No intent filter has an `androidx.car.app.category.*` value. | `AndroidManifest.xml` |
| `androidx.car.app.minCarApiLevel` | Not declared | `AndroidManifest.xml` |
| Services | `LegRelayService` (foreground, type `location`) and `PushService` (foreground, type `dataSync`). They are not car services. | `AndroidManifest.xml:45-55` |
| Car screen UI | None. No `Session`, no `Screen`, no template. | All files |
| Only car function | One notification with `CarAppExtender` and a "Navigate" action | `CarAdvanceNotifier.kt:71-99` |

Conclusion: Scout Guide does not run in Android Auto today. The plan was a prompt on the car screen that starts Google Maps for the next house.

### 5.2 Why the notification does not work

1. No code starts the leg-relay. So no code calls `CarAdvanceNotifier.showAdvance`.
2. `CarPendingIntent.getCarApp` receives an intent with the action `ACTION_VIEW` and a `google.navigation:` URI (lines 75-82).
3. The library accepts only three intent types: the app's own `CarAppService`, `CarContext.ACTION_NAVIGATE` with a `geo:` URI, or a `tel:` call.
4. For other intents the library throws `InvalidParameterException` with the text "The intent is not for a supported action". I read this in the library source.
5. The exception occurs before `notify` (line 101). So the phone also shows no notification.
6. `LegRelayService.advanceTo` puts the call in `runCatching` (line 97). The exception is silent.
7. After the exception, line 102 does not run. The current stop does not change. The service then calls `/relay/arrived` again at each location update inside the radius.
8. The Android Auto documentation describes the `notification` capability for `MessagingStyle` notifications with reply and mark-as-read actions. This notification has neither. It is probable that the car screen ignores it.
9. The library documentation says to post car notifications with `CarNotificationManager`. The code uses `NotificationManagerCompat` (line 101).
10. `scout/android/README.md:30-33` says that the behavior on a real head unit was not tested.

Items 2 to 7 are facts from the code and the library source. I did not run the app.

### 5.3 Facts for the Android Auto goal (from Google documentation)

- An app draws on the car screen through Car App Library templates. The library categories are navigation, POI, IoT, weather, media, messaging and calling.
- A POI app declares `androidx.car.app.category.POI` on its `CarAppService`. It can use `PlaceListMapTemplate` and `MapWithContentTemplate` with the permission `androidx.car.app.MAP_TEMPLATES`.
- The comment in `routers/listings.py:2-3` shows that the first plan had "the optional Android Auto POI surface" for `/listings/near`.
- For a test in a real vehicle, the phone must install the app from a trusted source such as Google Play.
- The Android Auto developer option "Unknown sources" does not apply to Car App Library apps. So an APK from `/ui/scout.apk` cannot show a template app on a real car screen.
- Google Play internal testing and internal app sharing have no car review. Closed testing has a review that does not block.
- Android Auto does not support browser apps. Parked browsers are for Android Automotive OS only. So Android Auto has no official path for the WebView.
- A Google Play developer account is necessary for the official path. Estimate: a one-time fee of 25 USD. I did not check this fee against a source.

### 5.4 The third-party method that the owner remembers

- A BGR article of 2026-08-12 lists three apps for sideload: CarStream, Fermata Auto and Screen2Auto. Screen2Auto mirrors the phone screen.
- The article names the unofficial store AAAD (Android Auto Apps Downloader) as an install method.
- The article says that these apps "can behave unpredictably or stop working after a system update". Google prohibits this type of app.
- I did not find the step "remove an official app" in a source. A guide from the AAAD project speaks of an Android Auto downgrade. That source is not independent.
- Nothing in the current code helps or blocks this method. The method shows the phone app as it is.
- This method needs its own research step. It is not a code question.

## 6. "Drive with me" (Window Shop)

### 6.1 Where the code is

| Item | Location |
|---|---|
| Button "Window Shop" | `scout/backend/app/web/index.html:131` |
| Panel, grid, detail card | `index.html:148-152` |
| Logic | `app.js:1587-1696` (`wsToggle`, `wsRefPoint`, `wsTick`, `wsRender`, `wsExpand`, `wsBack`) |
| Layout | `style.css:544-570` (`body.ws-on`, `#ws-panel`, `#ws-grid`, `.ws-tile`) |
| Location code | `app.js:1000-1037` (`setMe`, `nativeGeo`, `startLocationTracking`, `useMyLocation`) |
| Listing load | `app.js:1163-1182` (`refreshMap`), `app.js:957` (`moveend` handler) |
| Native side | `MainActivity.kt:181-191` (geolocation grant), `:547-564` (`geo()`) |

There is no native Android code for Window Shop. The function is part of the map tab in the SPA.

### 6.2 How it works

1. The user taps "Window Shop". `wsToggle` hides the header, the tabs and the filters. The map takes 42% of the screen height.
2. The code enables the listings layer. The map moves to the user position at zoom 16 (`app.js:1602`).
3. A timer calls `wsTick` each 2.5 seconds (`app.js:1603`).
4. `wsTick` reads `ScoutNative.geo()`. It moves the blue dot. It moves the map center when the position is more than 25 m from the center (`app.js:1623-1629`).
5. Each map move starts `refreshMap` after 250 ms (`app.js:957`).
6. `refreshMap` calls `GET /listings/search` with the map bounds, the map filters and `limit=3000` (`app.js:1174-1181`).
7. `wsRender` sorts the loaded listings by distance to the user. It keeps the four nearest (`app.js:1634-1635`).
8. The four listings get red pins on the map and four photo tiles in a 2 by 2 grid. The grid changes only when the set of four changes.
9. A tap on a tile or a pin opens a detail card. The card calls `GET /listings/detail` and then `GET /listings/gallery` (`app.js:1659`, `:1691`).
10. Without a GPS position, the map center is the reference point (`app.js:1616-1620`).

### 6.3 `/listings/near`

- The endpoint exists (`routers/listings.py:94-138`). It uses `ST_DWithin` and the PostGIS nearest-neighbor order on a `geography` column.
- Parameters: `lat`, `lng`, `radius_m` (default 8000), `limit` (default 25), `min_beds`, `open_house_only`, `max_price`.
- No code calls it. The SPA does not call it. The Android code does not call it. Only the README files name it.
- It does not exclude `off_market` and `sold` rows. `/listings/search` excludes them (`listings.py:45-48`).
- It has fewer filters than the map: no minimum price, no baths, no listing date.

### 6.4 What the function needs from the phone

| Need | Current state |
|---|---|
| A fresh position each 1 to 5 seconds while the app is on the screen | The WebView `watchPosition` gives live positions (`app.js:1025`). `geo()` gives the last known position with no age check. That value replaces the live position at each tick (`app.js:1623`). |
| Foreground location permission | Requested at the first start (`MainActivity.kt:470-484`) |
| Background location permission | Not necessary for this function. The app requests it (`MainActivity.kt:493-502`). |
| A screen that stays on | Missing. No `FLAG_KEEP_SCREEN_ON` in the shell. No wake lock in the SPA. |
| Full screen | The SPA calls `requestFullscreen` (`app.js:1605`). The shell has no `onShowCustomView`. It is probable that the call has no effect in the APK. |
| Mobile data and a valid session | Present. The session is the WebView cookie. |
| Heading or speed | Not used |

### 6.5 What the function needs from the backend

| Need | Current source |
|---|---|
| Listings near a point, with the map filters | `GET /listings/search` with a bounding box |
| Fields: id, address, lat, lng, price, beds, baths, sqft, thumbnail, source URL | `ListingNear` model (`listings.py:84-91`) |
| One listing with facts | `GET /listings/detail` (`meta.py:94-117`) |
| A photo set | `GET /listings/gallery` (`meta.py:128-169`). The first call for a listing loads the listing page through the scraper. |
| Thumbnails | The phone loads `thumbnail_url` directly from the Redfin or Zillow image CDN |
| Map tiles | The phone loads tiles directly from `tile.openstreetmap.org` (`app.js:946`) |

### 6.6 Limits of the current design

- The four "nearest" listings come only from the visible map. At zoom 16 the map is about 0.7 km wide (estimate). A listing 500 m ahead of the map edge is not a candidate.
- Above about 22 mph the phone moves more than 25 m in each tick. Then each tick starts one `/listings/search` call. Estimate: 24 calls each minute.
- Each call has a different bounding box. So the IndexedDB cache (`cget`) stores a new key for each call. The cache does not help here.
- Each call also clears and draws all map layers again (`app.js:1167`).
- The tiles show a photo, the price, beds, baths, area, the street and the distance. The design is for a passenger with the phone in the hand.

## 7. Build, signing and update path

### 7.1 Build

| Item | Value | Location |
|---|---|---|
| Gradle wrapper | 8.9 | `gradle/wrapper/gradle-wrapper.properties` |
| Android Gradle Plugin | 8.5.2 | `build.gradle.kts` (root) |
| Kotlin | 2.0.21, with the serialization plugin | `build.gradle.kts` (root) |
| `compileSdk`, `targetSdk` | 34 (Android 14) | `app/build.gradle.kts:9`, `:14` |
| `minSdk` | 26 (Android 8.0) | `app/build.gradle.kts:13` |
| Version in the source | `versionCode 6`, `versionName "1.5"` | `app/build.gradle.kts:15-16` |
| Java target | 17 | `app/build.gradle.kts:49-55` |
| Code shrink | Off for debug and release | `app/build.gradle.kts:35`, `:40` |
| Package | `com.scout.app` | `app/build.gradle.kts:12` |

- The repository has no build script, no CI file and no container file for the Android build.
- A comment says that a build container mounts the `android` folder at `/work` (`app/build.gradle.kts:21-25`). The container definition is not in the repository.
- The README says to open the project in Android Studio. That text is from the first scaffold.

### 7.2 Signing

- One keystore signs each build: `keystore/scout.jks`, alias `scout` (`app/build.gradle.kts:26-29`).
- The store password and the key password are plain text in the Gradle file (lines 27 and 29). Git tracks this file.
- The debug build type uses the release signing configuration (line 37). So `assembleDebug` gives an APK that installs as an update.
- The keystore file is not in Git (`.gitignore` excludes `*.jks`). The folder `scout/android/keystore` does not exist on this computer.
- The released APK is a debug build. `aapt2 dump badging` on `scout-1.5.apk` shows `application-debuggable`.
- The APK has no `META-INF` signature files. So it has an APK signature of scheme v2 or higher only. I could not print the certificate because this computer has no Java runtime.

### 7.3 Release and update

1. A person builds the APK in the container.
2. A person copies the APK to `scout/backend/app/web/scout-<version>.apk` and to `scout.apk`.
3. A person edits `scout/backend/app/web/version.json` (`apk`, `apk_file`).
4. The backend image copies the `web` folder. The backend serves the APK at `/ui/scout.apk` without authentication (`main.py:100`, `:148`).
5. The SPA shows a download link in Settings, About (`app.js:487-493`).
6. The user downloads the APK in a browser and permits the install from an unknown source.
7. Android installs the APK as an update when the signature is the same and the version code is not lower.

Facts about this path:

- The web folder holds five APK files: 1.2, 1.3, 1.4, 1.5 and `scout.apk`. `scout.apk` is identical to `scout-1.5.apk`. Each file is about 5.9 MB.
- All four versions have the file date 2026-06-17. No newer APK exists.
- The app has no update check. The version badge shows the value from `version.json`, not the installed version (`app.js:449`).
- The WebView has no `DownloadListener`. The APK link is on the app's own host, so the link stays in the WebView. It is probable that the link does nothing in the APK.
- Git ignores `*.apk`. The binaries are not in version control.
- The source changed after the last build. `MainActivity.kt:61-62` has a "v1.6" comment and the default `https://app.scoutguide.net:8443`. The version numbers did not change.
- The strings in `scout-1.5.apk` show the old default `https://scout.iamjason.net:8443`. The APK has no `scoutguide.net` string.
- `scout/caddy/Caddyfile:63-70` keeps the old host alive "until it's rebuilt". This is a function of caddy that only the old APK needs.
- `version.json` gives `https://app.scoutguide.net` without a port. The source default has port 8443. These are two different entry points: the Cloudflare Tunnel and caddy.

## 8. Defects

### 8.1 Security

| ID | Severity | Location | Defect |
|---|---|---|---|
| S1 | high | `PushService.kt:243`, `:203`, `:354`, `BackendClient.kt:28`, `:40`, `:54` | The native calls send no cookie and no token. Push works only because `/ws/activity` has no authentication (`activity.py:32-41`). With the auth gate on, the catch-up call and the debug call get 401. The code ignores the 401. |
| S2 | medium | `app/build.gradle.kts:27`, `:29` | The keystore password and the key password are plain text in a tracked file. The two values are the same weak value. |
| S3 | medium | `app/build.gradle.kts:34-38`, `scout-1.5.apk` | The released APK is a debug build. A person with USB debug access can read the app data, which includes the session cookie. |
| S4 | medium | `AndroidManifest.xml:25`, `MainActivity.kt:143` | The app permits cleartext HTTP to each host. The WebView permits mixed content. |
| S5 | medium | `PushService.kt:59`, `MainActivity.kt:62` | The two files have different default URLs. The push default is HTTP to a Tailscale host on port 8000. With no saved URL, push goes to a different host than the UI, without TLS. |
| S6 | medium | `MainActivity.kt:193`, `:387` | The JS bridge is available to each frame in the WebView. The host test is `baseUrl().contains(host)`. A host name that is a substring of the base URL stays in the WebView. Example: `e.net` is a substring of `app.scoutguide.net`. |
| S7 | low | `MainActivity.kt:182-190` | The WebView grants geolocation to each origin that asks. The comment assumes the origin is the backend. The code does not check it. |
| S8 | low | `AndroidManifest.xml:8`, `MainActivity.kt:493-502` | The app requests background location at the first start. Only the leg-relay needs it, and the leg-relay never runs. |
| S9 | low | `AndroidManifest.xml:17` | The app declares `SYSTEM_ALERT_WINDOW`. No code uses an overlay. |
| S10 | low | `AndroidManifest.xml:22` | `allowBackup="true"`. A device backup can include the cookie store and the preferences. |
| S11 | low | `PushService.kt:321-323` | A CAPTCHA alert opens the URL from the message in the browser. The message comes from a socket without authentication. With an HTTP base URL, a network attacker can select the URL. |
| S12 | low | `PushService.kt:340` | The debug report sends each alert title to `/push-debug`. That endpoint has no permission check and prints to the log (`activity.py:143-150`). |

Related finding from other reports: `/ui/scout.apk` needs no login (`core-auth.md`, D22).

### 8.2 Correctness

| ID | Severity | Location | Defect |
|---|---|---|---|
| C1 | high | `CarAdvanceNotifier.kt:75-82` | `CarPendingIntent.getCarApp` rejects an `ACTION_VIEW` intent. The method throws before the code posts the notification. See section 5.2. |
| C2 | medium | `LegRelayService.kt:97-104` | `runCatching` hides the exception from C1. Line 102 does not run. The service reports the same arrival again at each location update. |
| C3 | medium | `MainActivity.kt:552-560`, `app.js:1623` | `geo()` returns the most accurate last known position, not the newest. It has no age limit. Window Shop writes this value over the live WebView position at each tick. |
| C4 | medium | `MainActivity.kt:104-212` | The shell does not keep the screen on. The SPA has no wake lock. The screen can go dark during a drive. |
| C5 | medium | `PushService.kt:284-295`, `:192-207` | The service tries to connect each 60 seconds for an unlimited time. Each failure also tries a `/push-debug` POST. It does not check for a network. The owner stopped the backend on 2026-11-03, so a phone with the service does this now. |
| C6 | medium | `app/build.gradle.kts:15-16`, `MainActivity.kt:61-62` | The source has a "v1.6" change with no version change and no build. The released APK and the source have different default hosts. |
| C7 | medium | `app.js:1628`, `:1634`, `:1174` | Window Shop selects the nearest four only from the visible map. It starts one bounding-box search for each map move. See section 6.6. |
| C8 | medium | `AndroidManifest.xml:55`, `BootReceiver.kt:15` | The push service has the type `dataSync` and starts at boot. For a target of Android 15, a `dataSync` service has a limit of 6 hours in 24 hours. A boot receiver cannot start it. The current target is 34, so the rule does not apply today. |
| C9 | low | `LegRelayService.kt:74`, `:51` | After a restart with a null intent, `backend` has no value. The next arrival throws inside `runCatching`. The relay stops with no message. |
| C10 | low | `LegRelayService.kt:69`, `:112`, `:132` | The service calls `startForeground` before the permission check. Without the location permission, Android 14 throws a `SecurityException` for a `location` service. |
| C11 | low | `LegRelayService.kt:73-83`, `:55`, `CarAdvanceNotifier.kt:104` | The service never stops itself. The code writes `completed` and never reads it. `cancel` has no caller. |
| C12 | low | `LegRelayService.kt:56`, `:87`, `:95`, `:104`, `PushService.kt:176-177` | Flags that two threads use are plain fields (`advancing`, `closed`, `backoff`). |
| C13 | low | `LegRelayService.kt:81`, `NavHandoff.kt:27` | `startActivity` has no check for Google Maps. In the service the exception is not caught. |
| C14 | low | `BackendClient.kt:38` | The code builds the JSON body with string templates. A quote character in an ID breaks the body. |
| C15 | low | `BackendClient.kt:59` | The code finds `advance` messages with a text search on the full message, not with the `type` field. |
| C16 | low | `PushService.kt:155`, `:72` | Alerts with a backend ID use `1000 + id`. Alerts without an ID use a counter that starts at 1000. The two ranges can collide. |
| C17 | low | `PushService.kt:351-377` | A new install has `since_id=0`. It shows a maximum of 50 old alerts at one time. The backend returns the newest first (`notifications.py:79-82`). |
| C18 | low | `MainActivity.kt:149-179` | No `DownloadListener`. The APK link in the SPA probably does nothing in the app. |
| C19 | low | `MainActivity.kt:181-191` | No `onShowCustomView`. The full-screen request from Window Shop probably has no effect. |
| C20 | low | `AndroidManifest.xml:32` | `configChanges` does not include `screenLayout` and `smallestScreenSize`. A fold or a split-screen change loads the page again. |

### 8.3 Dead code and stale text

| Location | Finding |
|---|---|
| `MainActivity.kt:513-542` | `startRelay` and `navigateTo` have no caller in the SPA |
| `LegRelayService.kt`, `CarAdvanceNotifier.kt` | Not reachable, because `startRelay` has no caller |
| `BackendClient.kt:26-34`, `:52-66` | `planMostHouses` and `advanceEvents` have no caller in any file |
| `ItineraryModels.kt:14-30` | Only `planMostHouses` uses `RouteFilters` and `MostHousesRequest` |
| `MapNavProvider.kt` | No file refers to the interface or to `GoogleNavProvider` |
| `scout/android/app-build.gradle.kts` | Old dependency snippet. The real build file replaced it. |
| `scout/android/README.md:3-4`, `:19-28` | The text says the module is "not the full app UI yet". It names the ntfy app, a tailnet URL and a wrong path for `automotive_app_desc.xml`. |
| `ItineraryModels.kt:7-8` | The comment names a Kotlin Multiplatform core. No such code exists. |
| `routers/listings.py:94-138` | `/listings/near` has no caller |

Reachable Kotlin code: `MainActivity.kt` (without two bridge methods), `PushService.kt`, `BootReceiver.kt`. That is about 1,000 of 1,529 Kotlin lines.

## 9. Outbound network requests

### 9.1 Requests from the phone app

A phone request leaves from the phone connection. It leaves from the home IP address only when the phone is on the home Wi-Fi.

| # | Request | Source | Destination | Volume |
|---|---|---|---|---|
| 1 | SPA page and API calls | WebView | Backend host | Normal browser use by two persons |
| 2 | WebSocket `/ws/activity` | `PushService.kt:238-247` | Backend host | One connection for each Android phone. One ping each 30 seconds. |
| 3 | `GET /notifications?since_id=` | `PushService.kt:353` | Backend host | One call for each connection |
| 4 | `POST /push-debug` | `PushService.kt:195-204` | Backend host | One call for each socket event and each alert. Estimate: 2 to 4 calls for each alert. |
| 5 | Reconnect attempts while the backend does not run | `PushService.kt:290-295` | Backend host name (Cloudflare or caddy) | Estimate: 1,440 socket attempts and 1,440 POST attempts each day for each phone |
| 6 | `GET /listings/search` in Window Shop | `app.js:1174` | Backend host | Estimate: a maximum of 24 calls each minute above 22 mph |
| 7 | Map tiles | `app.js:946` | `tile.openstreetmap.org` | Estimate: 5 to 15 tiles each minute in Window Shop at city speed |
| 8 | Listing thumbnails | `app.js:1646` | Redfin and Zillow image CDN | Four images for each new set of tiles |
| 9 | Leaflet library | `index.html:13`, `:490` | `unpkg.com` | Two files for each start, with the browser cache |
| 10 | `POST /route/most-houses`, `POST /relay/arrived` | `BackendClient.kt:28`, `:40` | Backend host | Zero. The code is not reachable. |
| 11 | Navigation intent | `NavHandoff.kt:20-27` | Google Maps app on the phone | Zero today. Not a network call by this app. |
| 12 | Fused location | `LegRelayService.kt:113-116` | Google Play services on the phone | Zero today. The service does not run. |

### 9.2 Requests that the phone causes on the server

| # | Trigger | Path | Destination | From the home IP address | Volume |
|---|---|---|---|---|---|
| 13 | First tap on a listing in Window Shop | `GET /listings/gallery` to scraper `/fetch_extract` (`meta.py:128-169`) | Redfin or Zillow listing page | Yes | One page load for each listing, one time. No pacing. |
| 14 | Each alert | `notifications.py:68-70` to ntfy | ntfy container | No. Local container. | One POST for each alert. No subscriber exists (`meta-routing.md`). |

### 9.3 Build-time requests

| # | Request | Destination | From the home IP address | Volume |
|---|---|---|---|---|
| 15 | Gradle distribution and dependencies | `services.gradle.org`, Google Maven, Maven Central, Gradle plugin portal | Unknown. It depends on the build host. | One time for each clean build |

### 9.4 Risk to the home IP address

- The Android code makes no request to a listing site. It has no part in the reputation problem.
- Row 13 is the only path from this part to a listing site from the home IP address. The rebuild must not keep it.
- Rows 7 and 8 leave from the home IP address when the phone is on the home Wi-Fi. They are normal image loads at a low rate.

## 10. Native functions that an iPhone app must also have

The table lists each native function of the Android shell. It gives the need in the target.

| # | Function | Android today | Need on the iPhone |
|---|---|---|---|
| 1 | Show the server UI | WebView with a native error screen and Reload | Yes. A web view shell, or the SPA as an installed web app. |
| 2 | Keep the session | WebView cookie, 30 days | Yes. A persistent cookie store, or a token in the Keychain for native calls. |
| 3 | Foreground location for the map dot and for "drive with me" | Permission request, WebView geolocation grant, `geo()` bridge | Yes. "When In Use" permission and a live position stream to the map. |
| 4 | Keep the screen on in "drive with me" | Missing | Yes. Android needs it also. |
| 5 | Push notifications | Foreground service with a WebSocket | Yes, with a different design. See the notes below. |
| 6 | Open the correct view from a notification tap | `deeplink` extra to a hash route | Yes. The same hash routes can stay. |
| 7 | Send links to other apps | `handleExternal` for maps, phone, mail and other hosts | Yes. Maps links must open Apple Maps or Google Maps. |
| 8 | "Navigate to this house" | `google.navigation:` intent, no caller | Useful. A maps URL from the SPA can do this on the two platforms with no native code. |
| 9 | Start after reboot | Boot receiver for push | No. System push does not need it. |
| 10 | Change the backend URL | Native settings dialog | No. One constant host is sufficient for one couple. |
| 11 | Background location | Requested, not used | No. The owner removes the route planner. |
| 12 | Car screen | One notification that does not work | Not in the owner's scope for the iPhone. CarPlay needs a category entitlement from Apple (platform knowledge, not checked). |
| 13 | Update the app | Manual APK download | Yes. TestFlight or a direct install with the Apple Developer Program (99 USD each year, accepted). |

Notes on push (platform knowledge, not checked against a source in this analysis):

- iOS does not permit an app to hold a socket open in the background. A native iPhone app needs APNs.
- An installed web app on iOS 16.4 or later can receive Web Push without a native app.
- On Android, FCM or Web Push replaces the foreground service. The two services have no fee.
- The backend then needs a table of device push tokens for each user. It has none today.

## 11. Reasons for the verdicts

1. WebView shell: rewrite. The thin-shell idea is correct for the target. The code is one Android activity with a layout in code. The target needs the same shell on two platforms.
2. Link and deep-link rules: refactor. The hash-route deep link is simple and it works. The host test must be an exact match.
3. Native settings dialog: drop. The target has one constant public host. The test-notification button can stay as an idea.
4. JS bridge: rewrite. Two of three methods have no caller. `geo()` gives a stale value. The target needs a live position stream and a screen lock.
5. Push service: drop. It needs a permanent notification and a socket without authentication. It cannot work on an iPhone. The replay and deep-link ideas stay.
6. Boot receiver: drop. It exists only for the push service.
7. Leg-relay service: drop. The owner removes the route planner. The code never ran from the UI.
8. Android Auto notification: drop. It cannot work as written. It gives no listing view on the car screen.
9. Backend client: drop. All its endpoints belong to the route planner.
10. Route models: drop. Same reason.
11. Maps handoff: refactor. The function is useful for "take me to this house". A maps URL in the SPA replaces the native code.
12. Map provider interface: drop. It is a plan with no code.
13. Manifest: rewrite. It requests three permissions that the target does not need. It permits cleartext traffic.
14. Build and signing: rewrite. Secrets are in the source. The release is a debug build. The build environment is not in the repository.
15. README: rewrite. It describes a scaffold that no longer exists.
16. Window Shop: rewrite. The behavior is what the owner wants. The data path is wasteful and the position source is weak.
17. `/listings/near`: refactor. It is the correct base for drive mode. It needs the map filters and the status filter.

## 12. Code and ideas to use again

1. The thin-shell pattern: the server ships the UI, and the app is a frame. `README.md` at the repository root states this aim.
2. The native bar and error overlay outside the WebView (`MainActivity.kt:234-354`). The user can always reload.
3. Deep links as hash routes: `deeplink` extra to `<base>/ui/#<route>` (`PushService.kt:391-407`, `MainActivity.kt:209-228`, `app.js:1359`).
4. Alert catch-up with a `since_id` cursor (`PushService.kt:351-377`, `activity.py:127-130`).
5. One function that posts each notification, plus a test button (`PushService.kt:130-164`, `MainActivity.kt:423-439`).
6. A new channel ID when the channel importance must change (`PushService.kt:63-67`).
7. The link rule in `handleExternal`, with an exact host comparison.
8. The navigation URI `google.navigation:q=<lat>,<lng>&mode=d` (`NavHandoff.kt:20`).
9. The Window Shop interaction design (`app.js:1587-1696`, `style.css:544-570`):
   - Follow the GPS position at street zoom.
   - Show the four nearest listings that pass the map filters.
   - Mark the four with red pins.
   - Change the tiles only when the set changes.
   - Open a detail card with a photo swipe on a tap.
   - Use the map center when no GPS position exists.
10. The KNN query in `/listings/near` (`listings.py:118-127`).
11. The tool versions as a start point: Gradle 8.9, AGP 8.5.2, Kotlin 2.0.21, Java 17. They need an update.
12. The arrival pattern (fused location each 4 seconds or 15 m, radius 120 m). Use it only if a later function needs a geofence.

## 13. Risks for the rebuild

1. Android Auto has no code to use again. The WebView cannot show on the car screen by an official method. The car screen needs native template code.
2. A sideloaded Car App Library app does not show on a real car screen. The official path needs an install from Google Play. Internal testing is sufficient.
3. The Google Play path changes the release process. It needs a developer account, an app bundle and a signing plan. The APK download from the server stops for that app.
4. The unofficial mirror method can stop at each Android Auto update. Google prohibits it. The owner must accept that it can fail.
5. Photo tiles on a car screen while the car moves are a driver distraction. The official templates limit this by design.
6. Push needs a new design for the two platforms. The current design fails on an iPhone and with a target of Android 15.
7. A correct server breaks the old APK. An authenticated socket and a closed gate stop its push. Plan the removal of the old APK from each phone.
8. The old APK keeps its retry loop until a person removes the app. It calls the old host names.
9. The keystore may exist only on the Unraid server. Without it, a new build cannot update the installed app. The user must remove the old app first.
10. A new package or a new key means a new install. The local data is only the base URL and the cookie, so the loss is small.
11. Drive mode depends on a fresh position and a lit screen. The web view location path differs between Android and iOS. Test the two phones in a car.
12. Drive mode makes one search for each map move. The Utah data set is larger than the Boise set. Use one nearest query with a movement threshold.
13. The gallery call sends scraper traffic from the home IP address for each first tap. The rebuild must store photo URLs at collection time.
14. Two platforms can mean two shells. One shared shell or one installed web app keeps the system small.
15. The iPhone build needs Xcode and the Apple Developer Program. This computer has `xcodebuild`.
16. Drive mode loads tiles from the public OpenStreetMap server. That server has a usage policy. The tile source is a decision for the map design.
17. If the app keeps the background location permission, Google Play requires a declaration (platform knowledge, not checked). The target does not need the permission.

## 14. Open questions

1. Which base URL do the installed phones use: the old host, `app.scoutguide.net:8443`, or `app.scoutguide.net`?
2. Does a phone run the push service now? If yes, it tries to connect each minute.
3. Where is `keystore/scout.jks`? Does a backup exist?
4. Where is the build container definition? It is not in the repository.
5. Which Android phone and which car head unit does the owner use? Which Android version? Wired or wireless Android Auto?
6. Does the owner accept a Google Play developer account for the official Android Auto path?
7. Who uses "drive with me": the passenger with a phone, or the driver on the car screen?
8. Does the iPhone need the drive function on CarPlay, or is the phone screen sufficient?
9. Which alerts must arrive as push in the new system? CAPTCHA alerts stop if the scraper changes.
10. Must drive mode show only listings, or also events and campgrounds?
11. Did the "next stop" notification ever show on a real head unit?
12. Which third-party Android Auto method does the owner remember: Screen2Auto, AAAD, Fermata Auto, or a different one?

## 15. Checks that I ran

- I read each of the 12 files in the list fully.
- I read the related resource, Gradle and wrapper files.
- I searched `scout/backend/app` for `ScoutNative`, `startRelay`, `navigateTo`, "Window Shop", `geolocation`, `wakeLock` and `/listings/near`.
- I read `app.js` lines 940-1037, 1118-1239 and 1587-1696, and the routers `listings.py`, `activity.py` and `meta.py:88-169`.
- I ran `aapt2 dump badging` on `scout-1.5.apk`. Result: package `com.scout.app`, version code 6, version name 1.5, target SDK 34, debuggable.
- I compared `scout.apk` with `scout-1.5.apk`. They are identical.
- I searched the strings of the APK for host names and endpoint paths.
- I compared `MainActivity.kt` between commits `ea28d89` and `21bb312`. The only change is the default URL and its comment.
- I did not build the app. I did not run the app. I did not read `.env` files or `CREDENTIALS.local.txt`.
- This report does not print the keystore passwords, the CAPTCHA path token or the Tailscale host name.

## 16. Sources

- AndroidX Car App release page: <https://developer.android.com/jetpack/androidx/releases/car-app>
- `CarPendingIntent` reference: <https://developer.android.com/reference/androidx/car/app/notification/CarPendingIntent>
- `CarAppExtender` reference: <https://developer.android.com/reference/androidx/car/app/notification/CarAppExtender>
- `CarPendingIntent.java` source: <https://raw.githubusercontent.com/androidx/androidx/androidx-main/car/app/app/src/main/java/androidx/car/app/notification/CarPendingIntent.java>
- Car App Library project configuration and categories: <https://developer.android.com/training/cars/apps/library/set-up-project>
- POI apps for cars: <https://developer.android.com/training/cars/apps/poi>
- Test apps for cars (trusted source, "Unknown sources"): <https://developer.android.com/training/cars/testing>
- Distribute to cars (review for each track type): <https://developer.android.com/training/cars/distribute>
- Parked apps (platform table): <https://developer.android.com/training/cars/parked>
- Messaging notifications for Android Auto: <https://developer.android.com/training/cars/communication/notification-messaging>
- Android 15 behavior changes (foreground services): <https://developer.android.com/about/versions/15/behavior-changes-15>
- BGR, "3 Apps You Can Sideload On Android Auto", 2026-08-12: <https://www.bgr.com/2231215/apps-you-can-sideload-on-android-auto/>
