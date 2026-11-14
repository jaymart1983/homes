# Mobile research: iPhone and Android apps for a map-centric web app

- Date: 2026-11-14
- Scope: research only. This report changes no code and no container.
- Method: I read two repository files and the existing code reports. I measured the build tools on the owner's Mac. I read vendor documentation and price pages.
- Each estimate has the label "Estimate". Each fact has a source in section 10.
- Limit: the web search budget of this workflow run ended before I confirmed all facts. Section 9 lists each fact that I did not confirm.

## 1. Summary

1. Recommendation: build one web app with MapLibre GL JS. Make it an installable PWA. Put the same web app in a Capacitor 8 shell for iPhone and Android.
2. Fallback: use the PWA alone. It has no fee. It gives install, web push and the foreground drive mode on both phones.
3. The PWA cannot get a position when it is not visible. It cannot show data on a car screen. The Capacitor shell can do both with a small quantity of native code.
4. iPhone distribution: use TestFlight internal testing. It needs the Apple Developer Program at 99 USD each year. Each build stops after 90 days.
5. Push without ntfy: Web Push for the PWA, APNs for the iPhone shell, FCM for the Android shell. All three have no fee.
6. No CarPlay app category fits a listing browser. A request for a CarPlay entitlement will probably fail. This is my assessment, not a documented fact.
7. iOS 26 and later show small widgets and Live Activities on the CarPlay screen without a CarPlay app. This is the practical path for the iPhone.
8. The owner's Mac has no Xcode and no Android Studio. Both are free downloads.
9. Added cost for this topic: 8.25 USD each month (99 USD each year) for Apple. An optional one-time fee of 25 USD applies for Google Play.

## 2. Facts from the code and from the Mac

### 2.1 Code

| Fact | Source |
|---|---|
| The Android app is a thin native shell. A WebView loads the web UI from the backend. UI changes need no new APK. | `scout/android/app/src/main/java/com/scout/app/MainActivity.kt`, lines 42-56 |
| The manifest requests fine, coarse and background location, three foreground service permissions, boot start, notifications and the overlay permission. | `scout/android/app/src/main/AndroidManifest.xml`, lines 4-17 |
| The manifest permits cleartext HTTP traffic. | `AndroidManifest.xml`, line 25 |
| `PushService` holds a WebSocket to the backend in a foreground service. It replaced the ntfy phone app. | `AndroidManifest.xml`, lines 50-55 |
| The Android README describes a navigation engine and one Android Auto notification. It says that the module is "not the full app UI yet". | `scout/android/README.md`, lines 3-4 |
| The SPA uses Leaflet 1.9.4, not MapLibre. | `scout/backend/app/web/index.html`, lines 13 and 490 |
| The SPA uses `navigator.geolocation.watchPosition`. | `scout/backend/app/web/app.js`, line 1025 |
| The SPA has no service worker, no web app manifest and no wake lock. A search of `app.js` and `index.html` found none. | Search on 2026-11-14 |
| The SPA is 2,490 lines of JavaScript in one file. | `wc -l` on `app.js` |
| "Drive with me" has the name Window Shop. It is web code only. | `app.js`, lines 1587-1696. See `docs/rebuild/code/android.md`, section 6. |
| There is no iPhone code in the repository. | Repository file list |

### 2.2 The owner's Mac (measured 2026-11-14)

| Item | Result |
|---|---|
| macOS | 27.2.1, build 26B131 |
| CPU | Apple silicon (arm64) |
| Xcode | Not installed. Only the Command Line Tools are present. |
| Android Studio | Not in `/Applications` |
| Java runtime | Not installed |
| CocoaPods | Not installed |
| Node.js and npm | 25.2.0 and 11.19.1 |

## 3. Answers to the questions

### Q1. Compare a PWA, Capacitor, Expo or React Native, and native SwiftUI

Definitions:

- PWA: a web site that the user adds to the Home Screen. It opens without browser controls.
- Capacitor: an open-source tool. It puts a web app in a native iOS project and a native Android project. Plugins give the web code access to native functions.
- Expo and React Native: a framework that draws native controls from JavaScript code. It does not use the web page.
- SwiftUI: Apple's native UI framework. It makes Apple apps only.

| Criterion | PWA | Capacitor 8 | Expo or React Native | Native SwiftUI |
|---|---|---|---|---|
| Code bases for iPhone, Android and web | 1 | 1 web code base and 2 thin native projects | 1 for the phones. The web needs a different map component. | 3 (Swift, Kotlin, web) |
| Map engine | MapLibre GL JS | MapLibre GL JS, the same code | MapLibre Native through `@maplibre/maplibre-react-native` | MapLibre Native |
| Rewrite of the web UI | None | None | Full rewrite to React Native components | Full rewrite for each platform |
| iPhone install | "Add to Home Screen" in Safari | TestFlight or ad hoc | TestFlight or ad hoc | TestFlight or ad hoc |
| Apple Developer Program | Not necessary | Necessary | Necessary | Necessary |
| Push on iPhone | Web Push, only when installed | APNs | APNs | APNs |
| Position while the app is visible | Yes | Yes | Yes | Yes |
| Position in the background | No | Yes, with a plugin | Yes | Yes |
| Widget or Live Activity on CarPlay | No | Yes, with a Swift widget extension | Yes, with a Swift widget extension | Yes |
| Android Auto template app | No | Yes, with a Kotlin service | Yes, with a Kotlin service | Separate Android app |
| Build tools | None | Xcode and Android Studio | Xcode, or EAS cloud builds | Xcode and Android Studio |
| Fees | 0 | 99 USD each year | 99 USD each year. EAS Free plan: 0. | 99 USD each year |
| Work for one person (Estimate) | Lowest | Low | High | Highest |

Facts behind the table:

- Capacitor 8 is the active version. Its release date is 2025-12-08. It needs Xcode 26.0 or later, iOS 15.0 or later, and Android 7.0 (API 24) or later. [S19] [S20]
- Capacitor 7 gets extended support until 2026-12-08. Capacitor 9 had its first release candidate on 2026-11-12. Use version 8 now. [S19] [S29]
- Capacitor 8 uses Swift Package Manager by default. CocoaPods is optional. [S21]
- `@maplibre/maplibre-react-native` does not work in Expo Go. Its Expo page shows iOS and Android only. It does not show the web. [S40]
- The Expo Free plan includes 15 Android builds and 15 iOS builds each month, in a low-priority queue. The Starter plan is 19 USD each month plus usage. [S39]
- A React Native app and a web app would use two different map libraries. Each layer and each style would need two implementations. This is my analysis of [S40].
- SwiftUI gives the best access to CarPlay, widgets and Live Activities. It gives nothing for Android or the web.

### Q2. What can a PWA do on iOS in 2026?

The current iOS major version is 27. Xcode 27.2 includes the iOS 27.2 SDK. [S18]

| Function | State on iOS | Since | Source |
|---|---|---|---|
| Install | The user selects Share, then "Add to Home Screen". There is no install prompt API. `beforeinstallprompt` is not supported. | iOS 11.3 | [S5] |
| Install without a manifest | Each site that the user adds to the Home Screen opens as a web app by default. A manifest is not necessary. | iOS 26.0 | [S4] [S5] |
| Web Push | Supported, only for a web app on the Home Screen. | iOS 16.4 | [S1] |
| Push permission | The request must come from a direct user action, such as a tap on a button. | iOS 16.4 | [S1] |
| Apple Developer Program for Web Push | Not necessary. | iOS 16.4 | [S1] |
| Badge count on the icon | Supported for Home Screen web apps. | iOS 16.4 | [S1] |
| Declarative Web Push | Supported for Home Screen web apps. It needs no service worker. | iOS 18.4 | [S5] |
| Web Push in a `WKWebView` of a native app | Not supported. An Apple engineer said: "Web Push Notifications will not work in apps with a WKWebView." | Statement of July 2024 | [S7] |
| Geolocation | Supported. The standard gives positions only to a visible document. | iOS 2.0 | [S5] [S6] |
| Background geolocation | Not available. A hidden page gets no position. | - | [S6] |
| Background Sync, Periodic Background Sync, Background Fetch | Not supported. | - | [S5] |
| Screen Wake Lock (screen stays on) | Supported. In Home Screen web apps it works from iOS 18.4. | iOS 16.4 and 18.4 | [S5] [S8] |
| WebGL 2 | Supported. | iOS 15.0 | [S5] |
| WebGPU | Supported. | iOS 26.0 | [S4] [S5] |

Storage limits:

- A browser app permits one origin to use a maximum of 60% of the total disk space. [S2]
- A Home Screen web app has the same quota as the browser. [S2]
- Other apps, such as a Capacitor shell, permit one origin a maximum of 15% of the disk space. [S2]
- By default, storage is "best effort". The system can delete it under storage pressure, or when the site was not used for some time. [S2]
- A site can request persistent storage with `navigator.storage.persist()`. WebKit grants it by heuristics. One heuristic is whether the site is a Home Screen web app. [S2]
- Safari deletes script-written storage after 7 days of browser use without user interaction with the site. A Home Screen web app has its own day counter. WebKit said: "We do not expect the first-party in such a web application to have its website data deleted." [S3]
- The claim of a fixed 50 MB limit appears in some guides. The WebKit storage policy does not contain such a limit. [S2]

Conclusion for Scout Guide: a PWA on iOS can do the map, the data views, push and the foreground drive mode. It cannot work in the background.

### Q3. How can the owner distribute an iPhone app to two family members?

| Method | Cost | Expiry | Install and update | Limits |
|---|---|---|---|---|
| PWA | 0 | None | Safari, "Add to Home Screen". Updates come from the server. | See Q2. |
| Free signing (Personal Team) | 0 | The provisioning profile expires 7 days after issue. | Build in Xcode. Install again each week. | Maximum of 3 apps for each device. 10 App IDs and 3 devices, each for 7 days. Advanced capabilities need a membership. [S12] |
| Development install from Xcode, paid account | 99 USD each year | About 1 year. The engineer said "a similar limit". [S15] | Build in Xcode to the connected iPhone. | The device must be registered. |
| Ad hoc | 99 USD each year | "Ad Hoc provisioning profiles live for about a year." (Apple engineer) [S15] | Export an `.ipa` file. Install it on each registered device. | 100 iPhones for each membership year. [S14] |
| TestFlight, internal testers | 99 USD each year | Each build stops after 90 days. [S10] | The tester installs and updates in the TestFlight app. | 100 internal testers. Each must be an App Store Connect user. [S9] [S11] |
| TestFlight, external testers | 99 USD each year | 90 days [S10] | Invitation by email or link. | 10,000 testers. The first build needs a review. [S9] [S10] |
| Unlisted App Store app | 99 USD each year | No expiry found | A direct App Store link. | The app must go through App Review. [S16] |

More facts:

- The Apple Developer Program is 99 USD for each membership year. [S13]
- Apple connects the beta review to external testers: "If you invite external testers, your beta build may require review." [S10]
- A build that Xcode uploads as "TestFlight Internal Only" goes only to internal tester groups. [S11]
- One tester can use a maximum of 30 devices. [S9]
- Since 2026-04-28, an upload to App Store Connect needs Xcode 26 or later and the iOS 26 SDK. [S17]

Assessment for two persons:

- Free signing is not practical. The owner would install the app on his wife's iPhone each week.
- TestFlight internal testing is the least work for each update. The owner adds his wife as an App Store Connect user one time. No device registration is necessary.
- The owner must send a new build before day 90. Estimate: 15 to 30 minutes for each build. A scheduled reminder at day 60 prevents an expired app.
- Ad hoc is the alternative if the 90-day cycle is a burden. It needs one new profile each year. Each install needs the Mac or a self-hosted install link.
- If a build expires, the PWA at the same address continues to work. This is one more reason to keep the PWA.
- I did not read the TestFlight terms. I do not know if they restrict permanent personal use. See section 9.

### Q4. Which tools does the owner need? The owner has a Mac.

1. Xcode. The current release is Xcode 27.2. It needs macOS Tahoe 26.6 or later. The Mac has macOS 27.2.1. Xcode is a free download. [S18]
2. An Apple Developer Program membership, 99 USD each year. It is necessary for TestFlight, ad hoc distribution and push. [S12] [S13]
3. Node.js 22 or later for Capacitor 8. The Mac has 25.2.0. [S20]
4. The Capacitor CLI and platform packages from npm. They are free and open source.
5. Android Studio 2025.2.1 or later for the Android shell. It is a free download. [S20]
6. The TestFlight app on the wife's iPhone. Her Apple Account must be an App Store Connect user. [S11]
7. An APNs authentication key (a `.p8` file) from the developer account, for push. [S30]
8. Optional: a Firebase project for FCM on Android. It has no fee. [S31]
9. Optional: a Google Play Console account for the official Android Auto path. The fee is 25 USD, one time. [S52]

Not necessary: CocoaPods, a paid build service, a second Mac, and an Android phone for iPhone tests. Xcode includes an iPhone simulator.

### Q5. How can the app send push notifications without the ntfy container?

Plain explanation of ntfy: ntfy is a small server that sends push messages to a phone app. In the current system it carries campground alerts, CAPTCHA alerts and "next stop" alerts (`README.md`, `scout/README.md`, `scout/scraper/app/relay.py`).

The backend already has its own push hub. Its file comment says that ntfy is an optional second path (`scout/backend/app/notifications.py`, lines 2-7).

The three free platform services replace it:

| Client | Service | What the backend needs | Fee |
|---|---|---|---|
| PWA on iPhone (Home Screen) and PWA in Android Chrome | Standard Web Push: Push API, Notifications API and a service worker [S1] | One VAPID key pair. The backend sends an encrypted HTTPS request to the endpoint of each subscription. | 0 |
| Capacitor shell on iPhone | APNs | One `.p8` key, the Key ID and the Team ID. The backend signs a JWT with ES256 and sends an HTTP/2 request to Apple. [S30] | 0 with the membership |
| Capacitor shell on Android | FCM | One Firebase project and its `google-services.json` file in the app. [S23] | 0 [S31] |

Facts:

- The Capacitor Push Notifications plugin returns an APNs token on iOS and an FCM token on Android. [S23]
- On iOS, the app must have the Push Notifications capability. [S23]
- On Android 13 and later, the app must request the notification permission. [S23]
- The backend must make a new APNs token (JWT) at least one time each 60 minutes. It must not make one more often than each 20 minutes. [S30]
- One APNs key can serve all apps of the team. [S30]

Recommended design:

1. Add one table for push subscriptions: user, type (`webpush`, `apns` or `fcm`), token or endpoint, and the last result.
2. Add one `notify(user, title, body, link)` function in the backend. It sends to each subscription of the user.
3. Start with Web Push only. It serves both phones through the PWA. It needs no vendor account.
4. Add APNs and FCM when the Capacitor shell is ready.
5. Remove the ntfy container. Remove the WebSocket foreground service (`PushService`) from the Android app.

Not confirmed: I believe that the Android WebView does not support the Push API. I did not confirm this from a source. See section 9.

### Q6. How well does MapLibre GL JS run in WKWebView and in the Android WebView?

Facts:

- MapLibre GL JS version 6 needs WebGL 2. It is ESM only. Version 6.0.0 came in July 2026. Version 6.16.0 came in October 2026. [S33] [S34]
- iOS supports WebGL 2 from version 15.0. Capacitor 8 has the same minimum, iOS 15.0. [S5] [S19]
- `WKWebView` and Safari use the same WebKit engine. A Capacitor app shows its web code in a `WKWebView`. This is general platform knowledge. I read no source for it in this run.
- Issue 7667 (open): iOS stops the WebView process after repeated loads of a 3D example. The reporter measured memory growth for each load. A maintainer thinks that the cause is in WebKit. [S35]
- Issue 8461 (closed 2026-10-22): iOS stops the web workers of a background page with no event. After the return, the map cannot load new tiles. The report names iOS Safari and the iOS WebView with version 6.9.0. I did not find the release that contains the correction. [S36]
- Issues 8837, 8689 and 8690 report defects after a loss of the WebGL context. [S37]
- A Chromium issue reports that the Android WebView is slower than the same PWA in Chrome. [S38]

Not found: I did not find a published benchmark of MapLibre GL JS in `WKWebView` or in the Android WebView. I cannot give a frame rate.

Assessment:

- The map engine is the same in the PWA and in the Capacitor shell. A defect in one will probably appear in the other.
- The risks are memory use and the return from the background. They are not specific to Capacitor.
- The listing count is small for a vector map. The database has 13,132 listings. Clustering or vector tiles keep the count of drawn points low. This is an estimate, not a measured result.

Recommended precautions:

1. Use a MapLibre GL JS release later than 2026-10-22.
2. Listen for the `webglcontextlost` event. Make the map again after a loss.
3. Test the map when the page becomes visible again. Make the map again if tiles do not load.
4. Use one map instance for the full session. Do not load the page again to change views.
5. Test on the two real phones in the first week of the rebuild. Use the full listing set.

### Q7. What does the "drive with me" function need on iOS?

Case A: the app is visible on the phone. A passenger holds the phone, or the phone is on a mount.

1. Location permission for the site or the app ("While Using the App").
2. An HTTPS address. The Geolocation standard refuses a non-secure context. [S6]
3. `watchPosition` for a continuous position. This works in the PWA and in the shell. [S6] [S24]
4. A screen that stays on. The PWA can use the Screen Wake Lock API from iOS 18.4. [S5] [S8]
5. One backend request for the nearest listings. The endpoint `/listings/near` exists and has no caller. See `docs/rebuild/code/android.md`, section 6.3.
6. A mobile data connection.

Case A needs no native code. The PWA can do it.

Case B: the screen is locked, or a different app is visible, for example a navigation app.

1. A native shell. A PWA gets no position when it is not visible. [S6]
2. The Background Modes capability with "Location updates". This adds `UIBackgroundModes` with the value `location` to `Info.plist`. [S27]
3. The two location purpose texts in `Info.plist`: `NSLocationWhenInUseUsageDescription` and `NSLocationAlwaysAndWhenInUseUsageDescription`. [S24] [S25]
4. A location session that starts while the app is in the foreground. [S27]
5. A background location plugin. The official Capacitor Geolocation plugin "does not support background geolocation directly". [S24]
6. One option: `@capacitor-community/background-geolocation`. It has an MIT license. Version 1.2.27 added support for Capacitor 8. [S25]
7. A way to show the result without the web page: a local notification or a Live Activity.

Limits of a WebView app:

- iOS suspends most apps soon after they go to the background. A suspended app gets no location updates. An active location session with the background mode prevents this. [S27]
- JavaScript in a `WKWebView` stops when iOS suspends the app. An Apple engineer said that this is by design. [S28]
- A plugin vendor says that position events reach the web code only "while the web view is alive". The native side can continue to record positions. [S26]
- "When In Use" permission is sufficient for a session that starts in the foreground. "Always" permission adds a restart after termination, for region monitoring and significant changes only. [S26]
- iOS can stop the web workers of the map while the app is in the background. The map must recover when the app returns. [S36]
- On Android, the system throttles HTTP requests from the WebView after 5 minutes in the background. The plugin documentation recommends a native HTTP plugin. [S25]

Design consequence:

- Keep Case A as the main mode. It is simple and it works in the PWA.
- Add Case B only in the Capacitor shell. Put the "nearest listings" request in native code or in the plugin callback. Do not depend on JavaScript timers.
- Test on the real iPhone whether the web code continues to run with an active location session. The sources do not agree on this point.

### Q8. Which CarPlay categories and entitlements can show nearby places? Can a private developer get them?

Apple's CarPlay page lists these categories on 2026-11-14 [S41]:

- Audio
- Video
- Messaging and VoIP
- Navigation
- EV charging
- Fueling
- Parking
- Public safety
- Quick food ordering
- Voice-based conversational apps
- Driving task

Rules:

- Each CarPlay app needs an entitlement for its category. The developer requests it at Apple's CarPlay contact form and accepts the CarPlay Entitlement Addendum. [S42]
- "Apple reviews each application using predefined criteria." If the request meets the criteria, Apple adds the entitlement to the developer account. [S42]
- The documentation does not limit the request to companies. I did not find a statement on individual accounts.
- Developer forum posts report long waits and requests with no answer. [S47]

Categories that can show places near the car:

| Category | Entitlement key | Shows places with | Fit for Scout Guide |
|---|---|---|---|
| Navigation | `com.apple.developer.carplay-maps` [S42] | Turn-by-turn directions and guidance [S41] | No. Scout Guide gives no turn-by-turn guidance. |
| EV charging | `com.apple.developer.carplay-charging` [S42] | Point of interest template | No. Wrong purpose. |
| Parking | `com.apple.developer.carplay-parking` [S42] | Point of interest template | No. Wrong purpose. |
| Fueling | Key not confirmed | Point of interest template | No. Apple says a fueling app must do more than find a location. [S45] |
| Quick food ordering | `com.apple.developer.carplay-quick-ordering` [S42] | Point of interest template | No. Wrong purpose. |
| Driving task | `com.apple.developer.carplay-driving-task`, iOS 16 and later [S46] | Point of interest template [S45] [S48] | Probably no. See the notes after this table. |

Note on the table: the template column for EV charging, parking, fueling and quick food ordering comes from a secondary summary. I did not confirm it in Apple's guide.

Driving task facts:

- Apple said in 2022: "the primary purpose of these apps must be to enable tasks people need to do while driving". Apple added: "it's for tasks that actually help with the drive, not just a task to be done while you drive." [S45]
- Apple's example with the point of interest template is a road status app with "a very short list of important items". [S45]
- Search extracts of the CarPlay Developer Guide of October 2026 show one more rule for driving task apps. The rule is: "Do not create POI (point of interest) apps that are focused on finding locations on a map." I could not open the PDF directly. The file is larger than the size limit of the tool. [S43]

Answer: a private developer with a paid membership can send a request. I found no category whose rules fit a house listing browser. My assessment is that Apple will probably refuse the request. This is not a documented result.

The path without an entitlement:

- Apple said this in 2025. "If your app supports widgets or Live Activities, you can make them available to drivers in CarPlay, even if you don't have a CarPlay App." [S44]
- A widget must support the `systemSmall` family. It appears to the left of the CarPlay Dashboard. [S41] [S44]
- "When a supported Live Activity begins on iPhone, it automatically shows up in CarPlay Dashboard." A Live Activity is not interactive in CarPlay. [S44]
- Apple presented this as a function of iOS 26. [S44]

For Scout Guide this means: a Live Activity can show the nearest listings on the car screen while the drive mode runs. It needs a small Swift widget extension in the iPhone project. The Capacitor project permits this. The PWA does not. The driver cannot tap the Live Activity in CarPlay.

### Q9. Recommend one option with one code base for iPhone, Android and the web

Capacitor 8 around a PWA. See sections 4 and 5.

## 4. Fit for this app

The app has two users, one maintainer, a map as the primary view, and a small budget.

| Option | Fit | Reason |
|---|---|---|
| Capacitor 8 shell around the PWA | Strong | One web code base. Native functions only where they are necessary. The cost is the Apple fee that the owner accepted. |
| PWA only | Possible | No fee and no build tools. It fails two goals: background position and the car screen. |
| Expo or React Native | Weak | A full UI rewrite. Two map libraries for phone and web. The benefit is small for two users. |
| Native SwiftUI | Weak | Three code bases for one maintainer. Android and web get nothing from the Swift code. |

The Capacitor choice agrees with the current design. The current Android app is a WebView shell with a native bridge. Capacitor is the same idea with maintained plugins and an iPhone project.

No option costs more than the budget.

## 5. Recommendation

Primary: one web app, built as a PWA, in a Capacitor 8 shell for iPhone and Android.

1. The web app is the product. It runs in a desktop browser, as a PWA and in the shell.
2. The shell adds four native functions: APNs or FCM push, background position, a screen that stays on, and car screen parts.
3. Distribute the iPhone app with TestFlight internal testing.
4. Distribute the Android app as an APK from the owner's server, as now.

Fallback: the PWA alone.

1. Use it if the owner does not want Xcode, the Apple fee or the 90-day build cycle.
2. It gives the map, the data views, Web Push and the foreground drive mode.
3. It does not give a background position, a CarPlay Live Activity or an Android Auto app.

The fallback is also the first phase of the primary option. No work is lost.

## 6. Recommended design

### Phase 1: PWA (no fee, no Apple account)

1. Add a web app manifest with the name, the icons and `display: standalone`.
2. Add a service worker. It receives push messages. It can cache the app files.
3. Add Web Push with a VAPID key pair. Show an "Enable notifications" button. iOS needs a tap for the permission request. [S1]
4. Write the drive mode with `watchPosition`, the Screen Wake Lock API and `/listings/near`.
5. Call `navigator.storage.persist()` after install. [S2]
6. Show install instructions for the iPhone. iOS has no install prompt. [S5]
7. Test the MapLibre map on both phones with the full listing set.

### Phase 2: Capacitor shell

1. Install Xcode 27.2 and Android Studio. Join the Apple Developer Program.
2. Add Capacitor 8 to the web project. Add the iOS platform and the Android platform.
3. Add the plugins: Push Notifications, Geolocation, a background location plugin, and a keep-awake function.
4. Make the APNs key. Make the Firebase project.
5. Make a TestFlight internal group. Add the wife's Apple Account as an App Store Connect user.
6. Replace the current Android project in `scout/android` with the Capacitor Android project.
7. Add a reminder at day 60 after each TestFlight upload.

One decision for the plan step: how the shell gets the web files.

| Choice | Benefit | Cost |
|---|---|---|
| The shell loads the web app from `app.scoutguide.net` (`server.url`) | A UI change is live immediately on both phones. This is how the current APK works. | Capacitor documents `server.url` as "not intended for use in production". The app shows an error page without a connection. [S22] |
| The shell contains the web files | The app starts without a connection. This is the documented method. | Each UI change needs a new iPhone build and a new APK. |

My recommendation for a private app with one maintainer is the first choice, with a local error page (`server.errorPath`). The owner must accept that it is not the documented production method.

### Phase 3: car screens (optional)

1. iPhone: add a Swift widget extension with one `systemSmall` widget and one Live Activity for the nearest listings. iOS 26 or later shows them in CarPlay. [S44]
2. Android: see section 8.

## 7. Costs

| Item | Cost | Necessary for |
|---|---|---|
| PWA, Web Push, MapLibre GL JS, Capacitor, Xcode, Android Studio | 0 | All phases |
| APNs and FCM | 0 [S31] | Phase 2 push |
| Apple Developer Program | 99 USD each year, or 8.25 USD each month [S13] | Phase 2 and 3 on iPhone |
| Google Play Console | 25 USD one time [S52] | Only the official Android Auto path |
| Expo EAS Starter plan (not recommended) | 19 USD each month plus usage [S39] | Not necessary |

The owner asked if map tiles and email cost money. This report did not research those prices. The mobile choice adds no tile fee and no email fee. MapLibre GL JS is open source and has no license fee. The tile source and the mailboxes are topics of other reports.

## 8. Effect on the Android Auto goal

`docs/rebuild/code/android.md` section 5 covers Android Auto. Three facts connect to the choice in this report:

1. The official method is a template app with the Android for Cars App Library. The POI category has a `PlaceListMapTemplate` for "a list of the POIs alongside a map". [S50]
2. A real car accepts such an app only from a trusted source such as Google Play. Internal App Sharing or an Internal Test Track distribute the app "without going through the Google Play review process". [S49]
3. The Android Auto developer option for unknown sources "doesn't apply to apps built using the Android for Cars App Library". [S49]

A Capacitor Android project is a normal Android project. A Kotlin `CarAppService` can be part of it. A PWA cannot contain one.

One more Android fact: Google started developer verification for installed apps on 2026-09-30 in four countries. Google plans the global start in 2027. A free "limited distribution" account permits a maximum of 20 devices with no government ID and no fee. The owner will probably need this account for the APK in 2027. [S51]

## 9. Open questions and facts that I did not confirm

1. The search budget ended. I could not do more searches for items 2 to 7.
2. CarPlay Developer Guide: I could not open the PDF (larger than 10 MB). The driving task quotation and the category list of the guide come from search extracts and from Apple's CarPlay web page.
3. Free signing and push: Apple's comparison page says that advanced capabilities need a membership. I did not confirm the Push Notifications row in the capability table.
4. Android WebView and the Push API: not confirmed from a source.
5. JavaScript in a `WKWebView` during an active background location session: the sources do not agree. A test on the real iPhone is necessary.
6. MapLibre GL JS frame rate in the two WebViews: no benchmark found. A test on the two phones is necessary.
7. TestFlight terms: I did not read them. I do not know if they restrict permanent personal use of a beta build.
8. Development and ad hoc profile life: the source is one Apple engineer's forum answer ("about a year"), not a documentation page.
9. Which iOS version does the wife's iPhone have? Web Push needs 16.4. The wake lock in a PWA needs 18.4. CarPlay widgets and Live Activities need 26.
10. Does the wife's car have CarPlay? Does the owner's car have wired or wireless Android Auto?
11. Does the owner accept the Google Play fee of 25 USD and the identity verification for the official Android Auto path?
12. Does the owner accept `server.url` for the shell, or does he prefer web files inside the app?
13. One request through a third-party reader service returned no content. I did not use that service for a fact.

## 10. Sources

PWA and WebKit:

- [S1] WebKit, "Web Push for Web Apps on iOS and iPadOS": <https://webkit.org/blog/13878/web-push-for-web-apps-on-ios-and-ipados/>
- [S2] WebKit, "Updates to Storage Policy": <https://webkit.org/blog/14403/updates-to-storage-policy/>
- [S3] WebKit, "Full Third-Party Cookie Blocking and More" (7-day limit, Home Screen note): <https://webkit.org/blog/10218/full-third-party-cookie-blocking-and-more/>
- [S4] WebKit, "WebKit Features in Safari 26.0": <https://webkit.org/blog/17333/webkit-features-in-safari-26-0/>
- [S5] M. Firtman, "iOS PWA Compatibility", updated 2026-10-13 (secondary source): <https://firt.dev/notes/pwa-ios/>
- [S6] W3C, Geolocation specification: <https://www.w3.org/TR/geolocation/>
- [S7] Apple Developer Forums, Apple engineer on Web Push in `WKWebView`, July 2024: <https://developer.apple.com/forums/thread/760767>
- [S8] WebKit bug 254545, Wake Lock in Home Screen web apps: <https://bugs.webkit.org/show_bug.cgi?id=254545>

Apple distribution and tools:

- [S9] Apple, TestFlight: <https://developer.apple.com/testflight/>
- [S10] App Store Connect Help, "TestFlight overview": <https://developer.apple.com/help/app-store-connect/test-a-beta-version/testflight-overview>
- [S11] App Store Connect Help, "Add internal testers": <https://developer.apple.com/help/app-store-connect/test-a-beta-version/add-internal-testers>
- [S12] Apple, "Choosing a Membership" (free account limits): <https://developer.apple.com/support/compare-memberships/>
- [S13] Apple Developer Program, "What's included" (99 USD): <https://developer.apple.com/programs/whats-included/>
- [S14] Apple Developer Account Help, "Devices overview" (100 devices): <https://developer.apple.com/help/account/devices/devices-overview>
- [S15] Apple Developer Forums, Apple engineer on profile life: <https://developer.apple.com/forums/thread/823069>
- [S16] Apple, "Unlisted app distribution": <https://developer.apple.com/support/unlisted-app-distribution/>
- [S17] Apple, "Upcoming requirements": <https://developer.apple.com/news/upcoming-requirements/>
- [S18] Apple, Xcode system requirements: <https://developer.apple.com/xcode/system-requirements/>

Capacitor:

- [S19] Capacitor support policy: <https://capacitorjs.com/docs/main/reference/support-policy>
- [S20] Capacitor environment setup: <https://capacitorjs.com/docs/getting-started/environment-setup>
- [S21] Capacitor, "Updating to 8.0": <https://capacitorjs.com/docs/updating/8-0>
- [S22] Capacitor configuration (`server.url`): <https://capacitorjs.com/docs/config>
- [S23] Capacitor Push Notifications plugin: <https://capacitorjs.com/docs/apis/push-notifications>
- [S24] Capacitor Geolocation plugin: <https://capacitorjs.com/docs/apis/geolocation>
- [S25] `@capacitor-community/background-geolocation`: <https://github.com/capacitor-community/background-geolocation>
- [S26] Capawesome, "Why iOS Stops Sending Background Location Updates", 2026-09-25 (vendor blog): <https://capawesome.io/blog/why-ios-stops-background-location-updates/>
- [S29] Capacitor releases: <https://github.com/ionic-team/capacitor/releases>

Location and push services:

- [S27] Apple, "Handling location updates in the background": <https://developer.apple.com/documentation/corelocation/handling-location-updates-in-the-background>
- [S28] Apple Developer Forums, JavaScript in `WKWebView` in the background: <https://developer.apple.com/forums/thread/64150>
- [S30] Apple, "Establishing a token-based connection to APNs": <https://developer.apple.com/documentation/usernotifications/establishing-a-token-based-connection-to-apns>
- [S31] Firebase pricing (Cloud Messaging: no cost): <https://firebase.google.com/pricing>
- [S32] Firebase Cloud Messaging documentation: <https://firebase.google.com/docs/cloud-messaging>

MapLibre:

- [S33] MapLibre Newsletter October 2026: <https://maplibre.org/news/2026-11-03-maplibre-newsletter-october-2026/>
- [S34] MapLibre GL JS v6.0.0 release notes (mirror): <https://newreleases.io/project/github/maplibre/maplibre-gl-js/release/v6.0.0>
- [S35] MapLibre GL JS issue 7667: <https://github.com/maplibre/maplibre-gl-js/issues/7667>
- [S36] MapLibre GL JS issue 8461: <https://github.com/maplibre/maplibre-gl-js/issues/8461>
- [S37] MapLibre GL JS issues 8837, 8689 and 8690: <https://github.com/maplibre/maplibre-gl-js/issues/8837>, <https://github.com/maplibre/maplibre-gl-js/issues/8689>, <https://github.com/maplibre/maplibre-gl-js/issues/8690>
- [S38] Chromium issue 40817676, WebView slower than PWA: <https://issues.chromium.org/issues/40817676>

Expo and React Native:

- [S39] Expo pricing: <https://expo.dev/pricing>
- [S40] MapLibre React Native, Expo setup: <https://maplibre.org/maplibre-react-native/docs/setup/expo/>

CarPlay:

- [S41] Apple, CarPlay for developers: <https://developer.apple.com/carplay/>
- [S42] Apple, "Requesting CarPlay Entitlements": <https://developer.apple.com/documentation/carplay/requesting-carplay-entitlements>
- [S43] Apple, CarPlay Developer Guide (PDF, not read directly): <https://developer.apple.com/download/files/CarPlay-Developer-Guide.pdf>
- [S44] Apple, WWDC25 session 216, "Turbocharge your app for CarPlay": <https://developer.apple.com/videos/play/wwdc2025/216/>
- [S45] Apple, WWDC22 session 10016, "Get more mileage out of your app with CarPlay": <https://developer.apple.com/videos/play/wwdc2022/10016/>
- [S46] Apple, CarPlay Driving Task App entitlement: <https://developer.apple.com/documentation/bundleresources/entitlements/com.apple.developer.carplay-driving-task>
- [S47] Apple Developer Forums, navigation entitlement request with no answer: <https://developer.apple.com/forums/thread/759267>
- [S48] Apple Developer Forums, templates permitted for a driving task app: <https://developer.apple.com/forums/thread/742293>

Android:

- [S49] Android Developers, "Test Android apps for cars": <https://developer.android.com/training/cars/testing>
- [S50] Android Developers, "Build a point of interest app": <https://developer.android.com/training/cars/apps/poi>
- [S51] Android Developers, developer verification: <https://developer.android.com/developer-verification>
- [S52] Google Play Console Help, registration fee: <https://support.google.com/googleplay/android-developer/answer/6112435>

## Verification

- Date: 2026-11-14
- Task: a second agent checked ten claims of this report. The agent tried to prove that each claim is wrong.
- Method: I opened the primary source of each claim. I opened a second source where one was available.
- Limit: the web search budget of this workflow run was used up before this check started. No search ran. I read pages by their direct address only.
- Effect of the limit: I could not search for 2026 news that contradicts a claim. As a substitute, I read the WebKit posts for Safari 26.0, 27.0, 27.1 and 27.2. I also read the firt.dev page of 2026-10-13.
- Result: 10 claims confirmed. 0 corrected. 0 refuted. 0 unverifiable. The recommendation stays valid.

### Verdicts

| # | Claim (short) | Verdict | Evidence |
|---|---|---|---|
| 1 | Web Push on iOS from 16.4, Home Screen web apps only, user action necessary, no Apple membership | Confirmed | WebKit: "Now with iOS and iPadOS 16.4, we are adding support for Web Push to Home Screen web apps." WebKit: "You do not need to be a member of the Apple Developer Program to use it." The firt.dev page of 2026-10-13 says "only for installed PWAs". <https://webkit.org/blog/13878/web-push-for-web-apps-on-ios-and-ipados/>, <https://developer.apple.com/documentation/usernotifications/sending-web-push-notifications-in-web-apps-and-browsers>, <https://firt.dev/notes/pwa-ios/> |
| 2 | Web Push does not work in a `WKWebView`. A Capacitor iPhone shell must use APNs. | Confirmed | Apple DTS engineer, July 2024: "You can use native push notifications with an app that also happens to have a `WKWebView`, but not Web Push." The WebKit posts for Safari 26.0 and 27.0 to 27.2 show no change. <https://developer.apple.com/forums/thread/760767>, <https://webkit.org/blog/18325/webkit-features-for-safari-27-0/> |
| 3 | The Geolocation standard gives positions only to a fully active, visible document | Confirmed | Specification step: "If document is not fully active or visibility state is not "visible", go back to the previous step". The document is a Candidate Recommendation Draft of 2026-11-05. <https://www.w3.org/TR/geolocation/> |
| 4 | TestFlight: 90 days, 100 internal testers who are App Store Connect users, beta review for external testers | Confirmed | "You can test a build for up to 90 days." "internal testers (up to 100 App Store Connect users with access to your content)". "If you invite external testers, your beta build may require review." <https://developer.apple.com/help/app-store-connect/test-a-beta-version/testflight-overview>, <https://developer.apple.com/help/app-store-connect/test-a-beta-version/add-internal-testers> |
| 5 | Free signing: profiles expire after 7 days, 3 apps for each device, no advanced capabilities, no distribution | Confirmed | "You can install up to 3 apps per device. Provisioning profiles that enable apps to be installed on a device will expire 7 days from issuance." <https://developer.apple.com/support/compare-memberships/> |
| 6 | Apple Developer Program: 99 USD for each membership year | Confirmed | "The Apple Developer Program is 99 USD per membership year, or in local currency where available." <https://developer.apple.com/programs/whats-included/> |
| 7 | Capacitor 8 is active (2025-12-08). Xcode 26.0, iOS 15.0, Android 7.0 (API 24). | Confirmed | Support policy: v8 "Active", December 8, 2025. Update guide: "Capacitor 8 requires Xcode 26.0+." and "minSdkVersion = 24". GitHub marks 8.6.2 as "Latest" (2026-11-12). Version 9.0.0-rc.0 is a pre-release. <https://capacitorjs.com/docs/main/reference/support-policy>, <https://capacitorjs.com/docs/updating/8-0>, <https://github.com/ionic-team/capacitor/releases> |
| 8 | CarPlay needs a category entitlement after an Apple review. Driving task apps must help with the drive. No category fits a listing browser (assessment). | Confirmed | "Apple reviews each application using predefined criteria." WWDC22: "it's for tasks that actually help with the drive, not just a task to be done while you drive." Apple's CarPlay page lists 11 categories. None is for house listings or general places. <https://developer.apple.com/documentation/carplay/requesting-carplay-entitlements>, <https://developer.apple.com/videos/play/wwdc2022/10016/>, <https://developer.apple.com/carplay/> |
| 9 | iOS 26: a `systemSmall` widget or a Live Activity shows in CarPlay with no CarPlay app. A Live Activity is not interactive there. | Confirmed | WWDC25: "you can make them available to drivers in CarPlay, even if you don't have a CarPlay App." "All you need to do is support the systemSmall widget family." "Live Activities in CarPlay are non-interactive." <https://developer.apple.com/videos/play/wwdc2025/216/> |
| 10 | Android Auto: the unknown sources option does not apply to Car App Library apps. Internal App Sharing and the Internal Test Track need no review. | Confirmed | "This setting applies to media, messaging notifications, and parked apps but doesn't apply to apps built using the Android for Cars App Library." A second page shows the form factor review "None" for internal sharing and internal testing. <https://developer.android.com/training/cars/testing>, <https://developer.android.com/training/cars/distribute> |

### Details that the check added

These details do not change a verdict. They help the plan step.

1. Claim 2: the Apple engineer also said that Service Workers work in a `WKWebView`. Only Web Push does not work there.
2. Claim 3: `getCurrentPosition` in a hidden document waits until the document is visible. I did not check how each browser implements the rule.
3. Claim 4: an individual membership can add App Store Connect users. Apple says such users "receive access only to your content in App Store Connect". The internal tester roles are Account Holder, Admin, App Manager, Developer and Marketing. Source: <https://developer.apple.com/support/roles/>
4. Claim 5: the capability table did not load fully. The Push Notifications row for a free account stays not confirmed.
5. Claim 7: Capacitor 9 had a release candidate on 2026-11-12. A stable version 9 will probably come soon. This is an estimate. Decide the version at the start of Phase 2.
6. Claim 7: I did not confirm that Capacitor 8.6.2 builds with Xcode 27.2. Apple's Xcode page shows deployment targets iOS 15 to 27 for Xcode 27.
7. Claim 8: Apple's entitlement page lists six keys. It does not list the driving task key. That key has its own page (iOS 16.0 and later).
8. Claim 8: I could not open the CarPlay Developer Guide PDF. The file is larger than the tool limit. The POI rule that section Q8 quotes stays not confirmed.
9. Claim 9: widgets support interaction on touchscreen vehicles. If the Dashboard is not visible, CarPlay shows the Live Activity as a notification.
10. Claim 10: Google's distribution page adds one step. The developer must add the Android Auto form factor in the Play Console (Advanced settings, Form factors). This report does not list that step.
11. Claim 10: the Play Console fee is 25 USD, one time. A personal account must verify an Android device with the Play Console mobile app. Internal testing has no access requirement. Sources: <https://support.google.com/googleplay/android-developer/answer/6112435>, <https://support.google.com/googleplay/android-developer/answer/14151465>

### Other facts of the recommendation that I checked

| Fact | Result | Evidence |
|---|---|---|
| Capacitor documents `server.url` as not for production. `server.errorPath` gives a local error page. | Confirmed | "This is not intended for use in production." <https://capacitorjs.com/docs/config> |
| `@capacitor-community/background-geolocation` supports Capacitor 8 from version 1.2.27. MIT license. | Confirmed | <https://github.com/capacitor-community/background-geolocation> |
| Android developer verification: start on 2026-09-30 in four countries, global in 2027. A limited distribution account permits 20 devices with no ID and no fee. | Confirmed | <https://developer.android.com/developer-verification> |
| Xcode 27 needs macOS Tahoe 26.6 or later. | Confirmed | The newest listed version is Xcode 27.3 beta. <https://developer.apple.com/xcode/system-requirements/> |

### Open items after this check

1. TestFlight terms: not read. I do not know if they restrict permanent personal use of a beta build.
2. Android Auto, third-party method: the owner remembers a method that runs any app in Android Auto. This report does not cover it. I could not search for it.
3. One candidate is AAAD. Its README says that AAAD "installs them in the correct way to have them in Android Auto". It lists Screen2Auto, AAStream and CarStream. The README says that a change by Google can break the method. The README does not say that the user must remove an official app. I did not confirm that AAAD is the method that the owner remembers. Source: <https://github.com/shmykelsa/AAAD>
4. The official path in Phase 3 (Car App Library and the internal test track) stays the documented method for a real car.

### Recommendation after the check

The recommendation stays valid. No checked claim changed. Add two items to the plan:

1. Add the Play Console step for the Android Auto form factor to Phase 3.
2. Decide between Capacitor 8 and Capacitor 9 at the start of Phase 2.
