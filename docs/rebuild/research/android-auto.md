# Scout Guide in Android Auto and the "drive with me" function

Research date: 2026-11-14.
Scope: one research topic for the rebuild plan. This report changes no code.

## 1. Summary

1. Android Auto permits third-party apps only in fixed categories. A listing browser fits the point-of-interest (POI) category. [G1]
2. Android Auto has no official method to show a web page or a WebView while the car moves. Browser apps are for Android Automotive OS only, and only while parked. [G1] [G8]
3. A sideloaded APK cannot show a template app on a real car screen. The "Unknown sources" option does not apply to Car App Library apps. [G4]
4. The official private path is Google Play internal testing or internal app sharing. These two tracks have no car review. [G6]
5. The cost of the official path is 25 USD one time for a Google Play developer account. The monthly cost is 0. [G26]
6. The method that the owner remembers is most probably a screen-mirror app (Screen2Auto or a similar app) from the unofficial store AAAD. I could not confirm this with the owner. See section 4, Q3.
7. In 2026 the unofficial methods work on some phones and fail on others. Android Auto updates stopped them in June, August and October 2026. [T8] [T5] [T9]
8. Fermata Auto is the only unofficial app with a maintained web browser and recent releases. It can probably show `app.scoutguide.net` on the car screen. I did not test this.
9. Recommendation: add a small native POI module to the Android app. Use `PlaceListMapTemplate`. Distribute it through Google Play internal testing.
10. Fallback: the "drive with me" screen on the phone in a dash mount, with spoken alerts. It works on the iPhone also. It has no cost.

## 2. Method and limits of this research

- The web search tool was not available in this run. Other steps of this workflow used the full shared search budget before this step started. I made 0 searches.
- I read each source page directly. Most sources are primary: Google developer documentation, Google Help pages, project repositories and one state statute.
- The step "use the extended search mode" was not possible. Facts about prices and 2026 status come from the pages that I read on 2026-11-14.
- I did not test an app on a phone or in a car.
- Each estimate has the word "Estimate". Each assessment that is mine has the words "my assessment".
- Section 9 lists the facts that I did not find.

## 3. Current code facts

| Fact | Location |
|---|---|
| The app declares the Android Auto metadata `com.google.android.gms.car.application`. | `scout/android/app/src/main/AndroidManifest.xml:41-43` |
| The capability file declares `<uses name="notification" />` only. The `template` line is a comment. | `scout/android/app/src/main/res/xml/automotive_app_desc.xml:6-7` |
| The manifest has no `CarAppService` and no `androidx.car.app.category.*` value. | `AndroidManifest.xml` |
| The build uses `androidx.car.app:app:1.4.0` and `app-projected:1.4.0`. | `scout/android/app/build.gradle.kts:63-64` |
| The stable Car App Library release is 1.7.0. Version 1.8.0-rc01 exists. | [G22] |
| The only car function is one notification with `CarAppExtender`. | `scout/android/app/src/main/java/com/scout/nav/CarAdvanceNotifier.kt:71-99` |
| The notification code uses `NotificationManagerCompat.notify`. The library documentation says to use `CarNotificationManager`. | `CarAdvanceNotifier.kt:101`, [G19] |
| "Window Shop" is web code. It follows the GPS position and shows the 4 nearest listings in a 2 by 2 grid. | `scout/backend/app/web/app.js:1587-1696` |
| The build targets SDK 34 and signs each build with a keystore that has a plain-text password. | `app/build.gradle.kts:9-15`, `:19-30` |

Conclusion: Scout Guide does not run in Android Auto today. No current code is reusable for the car screen.
`docs/rebuild/code/android.md` section 5 has more detail.

## 4. Answers to the questions

### Q1. App categories in 2026 and the map templates

Google's category table on 2026-11-14 [G1]:

| Category | Android Auto | Use while driving | Play tracks |
|---|---|---|---|
| Media (audio) | Yes | Yes | All |
| Messaging notifications | Yes | Yes | All |
| Templated messaging (labs) | Yes | Yes | Internal and closed testing only |
| Calling (labs) | Yes | Yes | Internal and closed testing only |
| Navigation | Yes | Yes | All |
| Point of interest (POI) | Yes | Yes | All |
| Internet of things (IoT) | Yes | Yes | All |
| Weather | Yes | Yes | All |
| Games (parked) | Yes | No. Parked only. | All |
| Video (parked) | No. Android Automotive OS only. | No | All |
| Browsers (parked, labs) | No. Android Automotive OS only. | No | Internal testing only |

- The Games category became generally available in September 2026. [G9]
- Parked apps on Android Auto need a phone with Android 15 or later. [G7] [G34]
- "Games are the only parked app category supported by Android Auto at this time." [G8]
- Android Auto stops a parked app when it detects vehicle motion. [G7]
- The POI category is for apps that "let the user discover and navigate to points of interest". [G1]
- The navigation category is for apps that give turn-by-turn directions. Rule NF-1: "The app must provide turn-by-turn navigation directions." [G9]

Templates that show a map with a list of places:

| Template | Category | Who draws the map | Car API level | Permission | Status |
|---|---|---|---|---|---|
| `PlaceListMapTemplate` | POI only | The host (Android Auto) | 1 | `androidx.car.app.MAP_TEMPLATES` | Current [G2] [G13] |
| `MapWithContentTemplate` with a list, grid, pane or message | Navigation, POI, weather | The app, on a `Surface` | 7 | `MAP_TEMPLATES` or `NAVIGATION_TEMPLATES`, plus `ACCESS_SURFACE` | Current [G11] [G15] |
| `PlaceListNavigationTemplate` | Navigation only | The app | 1 | `NAVIGATION_TEMPLATES` | Deprecated at API level 7 [G3] |
| `RoutePreviewNavigationTemplate` | Navigation only | The app | 1 | `NAVIGATION_TEMPLATES` | Deprecated at API level 7 [G3] |
| `MapTemplate` | Navigation only | The app | Not found | `NAVIGATION_TEMPLATES` | Deprecated at API level 7 [G3] |

- `NavigationTemplate` shows a map surface but no list. Only navigation apps can use it. [G3] [G16]
- `PlaceListMapTemplate` is "specifically designed for showing a list of the POIs alongside a map that is rendered by the host". [G2]

### Q2. Can a private person install a Car App Library app without the Play Store and use it in a real car?

Official answer: no.

- "To test your app in real vehicles, you must install it from a trusted source such as Google Play". [G4]
- The trusted stores are Google Play and ONE store. [G7]
- The "Unknown sources" option "applies to media, messaging notifications, and parked apps but doesn't apply to apps built using the Android for Cars App Library". [G4]

The official private path:

- "You can use Internal App Sharing or an Internal Test Track to distribute your app to devices without going through the Google Play review process." [G4]
- The car review for each track is: internal sharing, none. Internal testing, none. Closed testing, non-blocking. Open testing and production, blocking. [G6]
- An internal test can have a maximum of 100 testers. A new build is available to testers in minutes. [G27]
- Internal testing has no access requirement. The rule "12 testers for 14 days" applies only before production access. [G28]
- Internal app sharing gives a link. The link stops after 60 days. A maximum of 100 users can use one link. [G29]
- The Google Play developer account has a one-time fee of 25 USD. Google can ask for a government ID. [G26]

Android Auto developer settings [G4] [G5] [G10]:

1. Open the Android Auto settings on the phone.
2. Go to "About" and tap "Version".
3. Tap "Version and permission info" 10 times.
4. Accept the dialog "Allow development settings?".
5. The overflow menu now has the developer options.

The developer options that the documentation names:

| Option | Function | Source |
|---|---|---|
| Unknown sources | Permits media apps, messaging-notification apps and parked apps that do not come from a trusted store. It does not permit template apps. | [G4] |
| Start head unit server | Lets the Desktop Head Unit (DHU) connect to the phone through `adb forward tcp:5277 tcp:5277`. | [G5] |
| Enable debug overlay | Shows the template step count on the screen. | [G10] |

- The DHU is a desktop program that emulates a car screen. It connects through USB only (accessory mode or an ADB tunnel). [G5]
- The DHU guide tells the developer to compile and install the app on the phone. So the DHU is the official bench test for a build from Android Studio. [G5]

Wireless Android Auto:

- Wireless projection needs Android 11 or later, 5 GHz Wi-Fi in the phone, and a compatible car or stereo. [G32]
- The app check runs in Android Auto on the phone. I found no official text that makes app availability different for USB and wireless.
- One user report shows the same app behavior with a wireless adapter and with a USB cable. [T9]
- My assessment: an app from Google Play internal testing works the same on wireless and on USB. This is not a documented fact.

Unofficial paths exist. A community analysis of Android Auto 17.7 lists them [T6]:

1. The install record names the Play Store as the installer. The tool KingInstaller makes this record. [T13]
2. The head unit reports that it is a Google developer head unit. The DHU does this. The analysis infers that an AAWireless adapter in developer mode does this also.
3. A Google account on the phone owns the app in its Play library, with the same signing certificate. This is the internal testing path.
4. A rooted phone with an Xposed module that patches Android Auto.

- The same analysis says that `pm install -i com.android.vending` from the ADB shell fails. Android Auto reads the initiating installer, and that is the shell. [T6]
- This analysis comes from decompiled code. It is not a Google source. Its author says that Google can change the check in each update. [T6]

### Q3. The third-party method that the owner remembers

The owner's description has three parts:

1. One Android Auto app runs any app.
2. The user must remove an official app.
3. The user must install a special APK.

Most probable match (confidence: medium):

- The app: a screen-mirror app. Screen2Auto is the best-known one. It "mirrors the phone screen to the car display" and sends touch events to the phone. [T19]
- The source of the app: AAAD (Android Auto Apps Downloader). Its README credits Screen2Auto, AAStream, AA Mirror Plus, AAMirror, Fermata Auto and CarStream. [T1]
- The removal step: the AAAD wiki page "How to downgrade Android Auto". The steps are: [T3]
  1. Uninstall the Android Auto updates, or uninstall the app.
  2. Download an older Android Auto APK from APKMirror.
  3. Install that APK.
  4. Disable automatic updates for Android Auto in the Play Store.

A second match is possible:

- Fermata Auto with its "Fermata Mirror" function. The current install guide says to uninstall the existing Fermata install first. Then the user installs the APK again with KingInstaller. [T6]

Evidence against a "patched Android Auto APK" without root: I found no such project. The patch tools that I found all need root. See Q4.

The owner must confirm which app he saw. See section 8.

### Q4. Status of each method in 2026

| Method | What it is | Status in 2026 | Root | Install steps |
|---|---|---|---|---|
| AAAD | Unofficial store. It downloads third-party Android Auto apps and installs them "in the correct way". | Active. Version 2.8.5 has the date 2026-06-17. The last repository push is 2026-09-27. [T2] [T20] The README says for Android 14 and later: "compatibility still uncertain under 2.x.x". [T1] | No. Shizuku is optional. [T1] [T2] | 1. Download the AAAD APK from its GitHub releases. 2. Select an app in AAAD. 3. Install it through the Android installer. 4. On a Play Protect warning, use "Install anyway". 5. Open the app in Android Auto. [T1] |
| Screen2Auto | Screen mirror with touch input. Shows the phone screen on the car screen. | Listed as usable in a BGR article of 2026-08-12, for wired and wireless connections. [T19] I found no project page and no 2026 release data. The developer site refused the connection. | Not found in a source. | Through AAAD. [T1] No other steps found. |
| AA Mirror, AA Mirror Plus | Screen mirror apps. | Listed in the AAAD README. [T1] I found no project page and no 2026 data. The related root tool "AA Phenotype Patcher" is archived (2024-08-05). Its last push was 2020-03-06. [T15] [T20] | The patch tool for AA Mirror needed root. [T15] [T16] A non-root path in 2026: not found. | Through AAAD. [T1] |
| AAStream | Screen mirror app. | Listed in the AAAD README. [T1] The address `github.com/Eselter/AAStream` returns 404. [T20] No 2026 data found. | Not found. | Through AAAD. [T1] |
| CarStream | YouTube, Plex and local video player in a web wrapper. | The repository had its last push on 2021-11-13. [T20] The README has a notice from April 2018: "Google has blocked all custom apps on Android Auto, hence this app won't work anymore". [T14] BGR lists it in August 2026. [T19] | BGR says no root. [T19] The README sends rooted phones to version 2.0. [T14] | Through AAAD [T1], or sideload with "Unknown sources" [T19]. Not verified. |
| Fermata Auto | Open-source media player with a web browser, a YouTube module and a screen mirror ("Fermata Mirror"). | Active. Version 2.0.2 has the date 2026-08-18. Issues are open in November 2026. [T5] [T12] Version 2.0.2 disabled the full-screen mirror "because since AA 17.3 it's conflicting with MediaService". [T5] | No, with KingInstaller. Root with LSPosed is a second path. [T7] [T6] | See the steps after this table. |
| Patched Android Auto builds | A changed Android Auto APK. | I found no such build. I found three related methods. (a) Root tools that change Android Auto flags: AA AIO Tweaker (last push 2023-05-30) and AA Phenotype Patcher (archived). [T16] [T15] (b) An Xposed module in Fermata that patches Android Auto. [T7] (c) A proxy between phone and car: `aa-proxy-rs` lists "Enable developer mode", "Video in motion" and "Remove tap restriction". [T18] | (a) and (b): yes. (c): no root, but extra hardware. | (a) Grant root, select the patches, restart. [T16] (b) Root, LSPosed, enable the module for Android Auto. [T7] (c) A Raspberry Pi or an AAWireless adapter with the proxy firmware. [T18] |

Fermata Auto install steps with KingInstaller (from the community guide, October 2026) [T6]:

1. Export the Fermata settings. Uninstall Fermata Auto.
2. Install KingInstaller from its GitHub releases.
3. Install the Fermata Auto APK with KingInstaller. Use the classic method first.
4. Examine the install record with `adb shell dumpsys package me.aap.fermata.auto.dear.google.why`.
5. The record must show `installerPackageName=com.android.vending`.
6. If the record is wrong, install Shizuku. Enable the "Shizuku Trick" switch in KingInstaller. Install again.
7. Open "Customize launcher" in the Android Auto settings. Enable Fermata Auto and Fermata Mirror.
8. Install each Fermata update by the same method. A different method replaces the record.

User reports for this method in 2026 [T7] [T6]:

- Success: OnePlus 12R, ZTE Nubia, Moto G56 and iQOO 13 with Android 16. Samsung Galaxy S26 with Android Auto 18.0.
- Failure: Samsung Galaxy S23 Ultra with Android 16 and Android Auto 17.5. Oppo Find X9 Ultra.
- KingInstaller says that Shizuku fails on Samsung One UI. It tells Samsung users to use the classic method. [T13]

### Q5. Which methods can show a web page or a WebView app on the car screen with touch input?

| Method | Web page or WebView app on the car screen | Touch input | Source |
|---|---|---|---|
| Fermata Auto, web module | Yes. It has a built-in browser. A user reports that "Fermata Auto works out of the box with its built-in browser and YouTube plugin". | Yes. Reports describe touch use of the browser and YouTube. | [T11] [T12] [T7] |
| Fermata Mirror | Yes, indirectly. It mirrors the phone screen, so it shows the Scout app. | Yes, through an accessibility service. One report says that touch stopped after the Android 17 update. | [T5] [T9] |
| Screen2Auto | Yes, indirectly. It mirrors the phone screen. | Yes. It forwards touch events to the phone. | [T19] |
| AA Mirror, AA Mirror Plus, AAStream | Probably yes, as mirror apps. No current source. | Not found. | [T1] |
| "AA Browser" | The AAAD README names an app with this name. I found no other data. | Not found. | [T1] |
| CarStream | A web wrapper for YouTube. It is not a general browser. | Not found. | [T19] [T14] |
| AAAD, KingInstaller | No. These are installers. | Not applicable. | [T1] [T13] |
| Official template app (Car App Library) | No. Templates show text, icons, lists and a map only. | Yes, on template controls. | [G12] |
| Official parked app | An Activity can run on the car screen while parked. Android Auto supports only games now. It stops the app when the car moves. | Yes. | [G7] [G8] |

Open points for Fermata Auto and `app.scoutguide.net`:

- I did not find if the Fermata browser gives a web page the GPS position. "Drive with me" needs it.
- I did not find if the Fermata browser stays usable while the car moves.
- The owner can test both points in a parked car in a short time.

### Q6. Risks of each method

Driver distraction rules:

- Google: "Google takes driver distraction very seriously." Template apps exist to meet driver distraction standards. [G12]
- Rule SA-1: a template app must not show animated elements. Rule IU-1: no images, with small exceptions. Rule AC-1: a task must need five screens or fewer. [G9]
- Idaho Code 49-1401A: a person "shall not operate a motor vehicle while using a mobile electronic device". The statute permits GPS use if the driver does not enter data by hand. The first fine is 75 USD. [L1]
- The Idaho statute also prohibits video or moving images on a device screen, except images for vehicle operation or navigation. [L1]
- Utah: "It is illegal to manually use your phone while driving." The first fine is a maximum of 100 USD. The statute is Utah Code 41-6a-1716. [L2]
- I could not read the text of the Utah statute. The page did not load in the tool. [L3]
- I am not a lawyer. Read the two statutes before the first drive.
- BGR gives this advice for mirror apps: use them only when parked, or let a passenger operate them. [T19]

| Method | Driver distraction | Account and security | Failure after an update |
|---|---|---|---|
| Official POI template app | Low. The host draws the UI to its distraction rules. | Low. It needs a Google Play developer account with identity data. Internal tracks have no car review. [G6] | Low. The API is stable and has versions. [G22] |
| Phone in a dash mount | Medium. The full app is in view. A passenger must operate it. The statutes in [L1] and [L2] apply to the driver. | None. | None. |
| Fermata Auto browser | High. A full web UI is on the dash screen. | Medium. The method gives install rights to third-party tools. Play Protect shows a warning. [T1] The Fermata README warns of scam sites that copy its name. [T4] | High. See the list after this table. |
| Screen mirror apps | High. The app "lacks simplified menus". [T19] The mirror needs an accessibility service or root. | Medium to high. An accessibility service can read the screen. | High. |
| Root patches, Xposed modules | High. Some remove the tap limit and the speed limit. [T16] | High. Root removes Android protections. One report says an app detected the module as a hook tool. [T12] | High. |
| Proxy adapter with "Video in motion" | High. | Medium. Extra hardware sits between the phone and the car. | Medium. Not examined. |

Evidence of failure after updates in 2026:

1. 2026-06-19: Fermata Auto was no longer visible in Android Auto. Reports name Android Auto 17.1. The issue has more than 100 comments. [T8]
2. 2026-08-18: Fermata 2.0.2 disabled the full-screen mirror because of a conflict with Android Auto 17.3. [T5]
3. 2026-10-30: after an Android 17 update, Fermata Mirror was no longer full screen and touch input stopped (one report). [T9]
4. The AAAD README says that its method "can fail anytime". [T1]
5. BGR says that these apps "stop working after a system update" at times. [T19]

Account risk:

- I did not find a source that reports a Google account suspension for the use of these apps.
- BGR says that Google "strictly prohibits this kind of app". [T19]
- The AAAD README says that Play Protect shows a warning and can remove the downloaded apps. [T1]

A second risk for all sideloaded APKs:

- Google's developer verification started on 2026-09-30 in four countries. Google plans the global start for 2027. [G30]
- After that date, an unregistered APK needs the "advanced flow" (a one-time procedure with a wait of one day) or an ADB install. [G30]
- A Google Play Console account also registers apps that the developer distributes outside Google Play. [G30]
- So the 25 USD account also protects the direct APK install of Scout Guide.

### Q7. A Scout app for Android Auto in the POI category

Purpose: show the nearest listings on the car map while the car moves. Let the driver start navigation to one listing with one tap.

Manifest and build:

1. Declare a `CarAppService` with the category `androidx.car.app.category.POI`. [G2]
2. Declare the permission `androidx.car.app.MAP_TEMPLATES`. [G2]
3. Change `automotive_app_desc.xml` to `<uses name="template" />`. [G24]
4. Declare `androidx.car.app.minCarApiLevel`. [G12]
5. Use Car App Library 1.7.0 for `app` and `app-projected`. [G22]
6. Keep the location permission. The map shows the current position only with `ACCESS_FINE_LOCATION` or `ACCESS_COARSE_LOCATION`. [G14]

Screens (3 templates, inside the limit of 5):

| Screen | Template | Content |
|---|---|---|
| Nearby | `PlaceListMapTemplate` | The host map with the car position and one marker for each listing. A list with a maximum of 6 rows. Row title: price, beds, baths. Row text: street and distance. |
| Layers | `ListTemplate` | Listings, open houses, events, campgrounds and other POI layers. One layer is active at a time. |
| Detail | `PaneTemplate` | A maximum of 4 rows: price, address, size, status. Actions: "Navigate" and "Save". |

- "Navigate" sends `CarContext.ACTION_NAVIGATE` with a `geo:` URI. The default navigation app (Google Maps) starts the route. [G20]
- A marker label has a maximum of 3 characters. A price in thousands fits, for example "625". [G21]
- The host map is Google's map. So this design needs no map tiles and no map code in the car.

Update while the car moves:

1. A foreground service reads the position. The current `LegRelayService` already has the type `location`.
2. The app calls `GET /listings/near` when the car moved a set distance. Estimate: each 150 m to 300 m.
3. The app asks the host `ConstraintManager.isAppDrivenRefreshEnabled()`. If the answer is true, the app sends the new list. This refresh does not count as a step. [G17]
4. If the answer is false, the app sets an `OnContentRefreshListener`. The host then shows a refresh button. A user refresh does not count as a step. [G2] [G14]
5. For a new listing that matches the saved filters, the app posts a heads-up notification with `CarAppExtender` and `CarNotificationManager`. [G19]
6. A tap on the notification opens the detail screen. A start from a notification resets the step quota. [G18]
7. Limit the alerts. Estimate: one alert each 60 seconds as a maximum. The library says that frequent alerts "distract the driver and are discouraged". [G16]

The car app must not call `/listings/gallery`. That call starts a scraper page load (see `docs/rebuild/code/android.md`, section 6).

Template limits:

| Limit | Value | Source |
|---|---|---|
| Templates for one task | A maximum of 5. The last one must be a pane, message, navigation or similar end template. | [G10] [G18] |
| Result of a sixth template | "the host will display an error message to the user before closing the app" | [G18] |
| Refresh of `PlaceListMapTemplate` without a step | Only if the title, the row count and each row title stay the same. Or after a loading state. Or after a user refresh. Or with app-driven refresh on a host that has it. | [G13] [G17] |
| Update rate | The host throttles template updates. The documentation gives no number. | [G18] |
| Place list length | The host sets it. The library default is 6. "The host will ignore any items over that limit." | [G14] [G23] |
| Pane rows | The library default is 4. | [G23] |
| Row content | A maximum of 2 text lines. No toggle. No large image. Not an image and a marker together. | [G14] |
| Distance | Each row must have a `DistanceSpan`. | [G14] |
| Action strip | A maximum of 4 actions. | [G14] |
| Marker | A label of 3 characters or an icon. The host can ignore the color. | [G21] |
| Map style | None with `PlaceListMapTemplate`. The host draws the map. No price labels, no shapes, no heat map. | [G2] |
| Own map | Possible with `MapWithContentTemplate`, Car API level 7, `ACCESS_SURFACE`, and a dark theme (rule MR-1). | [G11] [G15] |
| Web content | None. No WebView, no HTML, no custom layout. | [G12] |
| Photos | Rule IU-1 permits images only in small cases. Plan for no photo gallery. | [G9] |
| Permission dialogs | The user must accept them on the phone, not on the car screen. | [G9] (VI-1) |

A variant with more freedom:

- `MapWithContentTemplate` lets the app draw its own map with price pins. Drawing on the surface is not a template update. So the pins can move at each position update. [G11]
- It needs a map renderer in a virtual display and more code. Estimate: two to three times the work of the first design.
- Start with `PlaceListMapTemplate`. Add the own map only if the host map is not sufficient.

A variant that I do not recommend:

- A navigation-category app can use `NavigationTemplate`. Each change is a refresh, and the template has in-screen alerts. [G16] [G3]
- Scout Guide gives no turn-by-turn directions. So it does not meet rule NF-1. [G9]
- The internal track has no review, so this would work in practice. It is still the wrong category.

### Q8. The design with the smallest risk

Recommended design:

1. A native Kotlin module in the Android app with the Car App Library. Category POI. Template `PlaceListMapTemplate`.
2. Distribution through Google Play internal testing. The owner's Google account is the one tester.
3. A foreground location service that calls `/listings/near` and posts limited car notifications.
4. "Navigate" gives the route to Google Maps on the car screen.

Why this has the smallest risk:

- It uses only documented functions. No Android Auto update in 2026 stopped template apps in my sources.
- Android Auto draws the UI. The driver sees a short list and a map, not a web page.
- It needs no root, no accessibility service and no unofficial installer.
- It works on USB and, by my assessment, on wireless Android Auto.
- It adds no container and no monthly cost.

Fallback design:

1. The "drive with me" screen in the phone app, with the phone in a dash mount.
2. The screen stays on. The app speaks a short alert for a new nearby listing. The car speakers play it through Bluetooth.
3. A passenger operates the phone. The driver does not touch it.

- The fallback works on the iPhone and on Android. It needs no Google account and no car function.
- `docs/rebuild/research/mobile.md` describes this mode as "Case A" and gives the iPhone details.
- For the wife's iPhone, that report also describes a Live Activity on the CarPlay screen. Apple says that Live Activities "are automatically shown in CarPlay Dashboard". [P1]

An experiment for the owner (not part of the product):

1. Install Fermata Auto with KingInstaller (Q4 steps).
2. Open `https://app.scoutguide.net` in the Fermata browser on the car screen, in a parked car.
3. Examine if the page gets the GPS position and if touch input works.

- This gives "Scout Guide in Android Auto" with no code. It can stop at each Android Auto update.
- Do not make the rebuild depend on it.

## 5. Options compared for this app

Context: personal use, two users, Salt Lake City and Boise, small monthly cost.

| Option | Shows on car screen | Works while the car moves | Cost | Work | Risk | Fit |
|---|---|---|---|---|---|---|
| A. Official POI template app, Play internal testing | List, markers on the host map, alerts | Yes | 25 USD one time | Estimate: 3 to 5 days | Low | Strong |
| B. Phone in a dash mount, spoken alerts | Nothing. The phone shows the full UI. | Yes | 0 | Part of the mobile rebuild | Low | Strong as fallback |
| C. Fermata Auto browser with `app.scoutguide.net` | The full web UI | Not verified | 0 | Estimate: 1 hour, no code | High | Possible as an experiment |
| D. Screen mirror (Screen2Auto, Fermata Mirror, AA Mirror, AAStream) | The phone screen | Yes, in reports | 0. AAAD Pro is 3.99 EUR. [T1] | No code | High | Weak |
| E. Navigation-category app with its own map | Own map, pins, alerts | Yes | 25 USD one time | Estimate: 8 to 12 days | Medium. Wrong category. | Possible, not necessary |
| F. Media app that speaks nearby listings | A browse list and audio | Yes | 0. "Unknown sources" covers media apps. [G4] | Estimate: 2 to 3 days | Medium. It bends the media category. | Possible |
| G. Official parked app | The full app Activity | No. Android Auto stops it in motion. [G7] | 0 to 25 USD | Not examined | Low | Not viable for this function |
| H. Root patches or a proxy adapter | The full UI without limits | Yes | Hardware or root | Not examined | High | Not viable |

Notes:

- Option A uses the same API (`/listings/near`) as option B. The two options share the server code.
- Option A serves only the Android phone. Option B serves both phones.
- No option needs a monthly payment. The 50 USD budget stays free for listing data.

## 6. Recommendation

1. Build option A. Keep the car module small: one service, one session, three screens.
2. Build option B first. The mobile rebuild needs it for the iPhone in each case.
3. Let the owner try option C in a parked car. Use the result only as information.
4. Do not build options D, E, G or H.
5. Keep option F as a later idea. It gives eyes-free alerts on a sideloaded APK.

Steps for option A:

1. The owner creates a Google Play developer account (personal). He pays 25 USD and completes the identity check. [G26]
2. He verifies an Android device with the Play Console app. Personal accounts need this before they publish. [G26]
3. Create the app in the Play Console with a package name that the owner controls, for example `net.scoutguide.app`.
4. Add the Car App Library module. Test it on the Desktop Head Unit first. [G5]
5. Upload the build to the internal testing track. Add the owner's Google account as a tester. [G27]
6. Install the app from the Play Store link on the phone.
7. Enable the app in "Customize launcher" in the Android Auto settings. Test in the car.
8. Do not promote the build to closed, open or production tracks. Those tracks start a car review. [G6]

## 7. Costs

| Item | Cost | Type | Source |
|---|---|---|---|
| Google Play developer account | 25 USD | One time | [G26] |
| Car App Library, Desktop Head Unit, Android Studio | 0 | Free tools | [G5] [G22] |
| Map in the car (host map of `PlaceListMapTemplate`) | 0 | No tile use by Scout Guide | [G2] |
| AAAD Pro (not recommended) | 3.99 EUR | One time, optional | [T1] |
| Monthly cost of the recommended design | 0 | | |

No item is more than the 50 USD monthly budget.

## 8. Open questions

1. Which app did the owner see: Screen2Auto, Fermata, AA Mirror or a different one?
2. Which Android phone and Android version does the owner have? Parked apps need Android 15. KingInstaller results depend on the phone brand.
3. Which car does the owner have? Is its Android Auto connection wired or wireless?
4. Does the owner accept the identity check for a Google Play developer account?
5. Does the Android Auto version in the owner's car support app-driven refresh? Only a test shows this.
6. Google Play has a minimum target SDK rule. The current build targets SDK 34. I did not check the 2026 value.
7. Does Google close a developer account that has only internal-test apps and little activity? I did not check this rule.
8. Does the Fermata browser give a web page the GPS position? Only a test shows this.
9. Which listing filters apply in the car: the saved map filters, or a separate "drive" profile?

## 9. Facts that I did not find

- A current project page, release date or root requirement for Screen2Auto, AA Mirror, AA Mirror Plus and AAStream.
- A non-root patched Android Auto APK.
- An official Google statement on action against user accounts for sideloaded Android Auto apps.
- The text of Utah Code 41-6a-1716.
- The throttle period for template updates.
- The place list limit that Android Auto 17 and 18 report in a real car. The value 6 is the library default.
- A confirmed report of a self-built app from Play internal testing in a real car. One user states that it works, without details. [T11] Google's documentation describes this path. [G4]
- The price of an AAWireless adapter.

## 10. Sources

Google and Android (read on 2026-11-14):

- [G1] Android for Cars overview, supported app categories: <https://developer.android.com/training/cars>
- [G2] Build a point of interest app: <https://developer.android.com/training/cars/apps/poi>
- [G3] Build a navigation app: <https://developer.android.com/training/cars/apps/navigation>
- [G4] Test Android apps for cars (real vehicles, unknown sources, developer mode): <https://developer.android.com/training/cars/testing>
- [G5] Desktop Head Unit: <https://developer.android.com/training/cars/testing/dhu>
- [G6] Distribute Android apps for cars (review for each track): <https://developer.android.com/training/cars/distribute>
- [G7] Android Auto platform page (trusted stores, parked apps): <https://developer.android.com/training/cars/platforms/android-auto>
- [G8] Add support for Android Auto to a parked app: <https://developer.android.com/training/cars/parked/auto>
- [G9] Android app quality for cars: <https://developer.android.com/docs/quality-guidelines/car-app-quality>
- [G10] Template restrictions: <https://developer.android.com/training/cars/apps/library/template-restrictions>
- [G11] Draw maps: <https://developer.android.com/training/cars/apps/library/draw-maps>
- [G12] Car App Library overview and project configuration: <https://developer.android.com/training/cars/apps> and <https://developer.android.com/training/cars/apps/library/set-up-project>
- [G13] `PlaceListMapTemplate`: <https://developer.android.com/reference/androidx/car/app/model/PlaceListMapTemplate>
- [G14] `PlaceListMapTemplate.Builder`: <https://developer.android.com/reference/androidx/car/app/model/PlaceListMapTemplate.Builder>
- [G15] `MapWithContentTemplate`: <https://developer.android.com/reference/androidx/car/app/navigation/model/MapWithContentTemplate>
- [G16] `NavigationTemplate`: <https://developer.android.com/reference/androidx/car/app/navigation/model/NavigationTemplate>
- [G17] `ConstraintManager`: <https://developer.android.com/reference/androidx/car/app/constraints/ConstraintManager>
- [G18] `Screen` (template quota, refresh, throttle): <https://developer.android.com/reference/androidx/car/app/Screen>
- [G19] `CarAppExtender`: <https://developer.android.com/reference/androidx/car/app/notification/CarAppExtender>
- [G20] `CarContext` (`ACTION_NAVIGATE`): <https://developer.android.com/reference/androidx/car/app/CarContext>
- [G21] `PlaceMarker.Builder`: <https://developer.android.com/reference/androidx/car/app/model/PlaceMarker.Builder>
- [G22] Car App Library releases: <https://developer.android.com/jetpack/androidx/releases/car-app>
- [G23] AndroidX source, default content limits: <https://raw.githubusercontent.com/androidx/androidx/androidx-main/car/app/app/src/main/res/values/integers.xml>
- [G24] Add support for Android Auto to a templated app: <https://developer.android.com/training/cars/apps/auto>
- [G26] Play Console Help, registration fee: <https://support.google.com/googleplay/android-developer/answer/6112435>
- [G27] Play Console Help, internal testing: <https://support.google.com/googleplay/android-developer/answer/9845334>
- [G28] Play Console Help, test requirements for new personal accounts: <https://support.google.com/googleplay/android-developer/answer/14151465>
- [G29] Play Console Help, internal app sharing: <https://support.google.com/googleplay/android-developer/answer/9844679>
- [G30] Android developer verification and its FAQ: <https://developer.android.com/developer-verification> and <https://developer.android.com/developer-verification/guides/faq>
- [G31] Android Debug Bridge (`install -i`): <https://developer.android.com/tools/adb>
- [G32] Android Auto Help, requirements: <https://support.google.com/androidauto/answer/6348019>
- [G34] Build games for cars: <https://developer.android.com/training/cars/parked/games>

Third-party projects and articles (read on 2026-11-14):

- [T1] AAAD, repository and README: <https://github.com/shmykelsa/AAAD>
- [T2] AAAD, releases (the year of each date comes from the API page): <https://github.com/shmykelsa/AAAD/releases> and <https://api.github.com/repos/shmykelsa/AAAD/releases>
- [T3] AAAD wiki, "How to downgrade Android Auto": <https://github.com/shmykelsa/AAAD/wiki/How-to-downgrade-Android-Auto>
- [T4] Fermata, repository and README: <https://github.com/AndreyPavlenko/Fermata>
- [T5] Fermata, releases (the year of each date comes from the API page): <https://github.com/AndreyPavlenko/Fermata/releases> and <https://api.github.com/repos/AndreyPavlenko/Fermata/releases>
- [T6] Fermata issue 846 and discussion 847, analysis of the Android Auto 17.7 app check and the KingInstaller guide: <https://github.com/AndreyPavlenko/Fermata/issues/846> and <https://github.com/AndreyPavlenko/Fermata/discussions/847>
- [T7] Fermata issue 811, "New method working in 2026": <https://github.com/AndreyPavlenko/Fermata/issues/811>
- [T8] Fermata issue 773, "Fermata Auto not visible on Android Auto": <https://github.com/AndreyPavlenko/Fermata/issues/773>
- [T9] Fermata issue 854, "Fermata Mirror no longer fullscreen": <https://github.com/AndreyPavlenko/Fermata/issues/854>
- [T10] Fermata issue 802, full-screen mirror and the media service: <https://github.com/AndreyPavlenko/Fermata/issues/802>
- [T11] Fermata issue 717, "Only Media Service": <https://github.com/AndreyPavlenko/Fermata/issues/717>
- [T12] Fermata, issue list: <https://github.com/AndreyPavlenko/Fermata/issues>
- [T13] KingInstaller: <https://github.com/fcaronte/KingInstaller>
- [T14] CarStream: <https://github.com/thekirankumar/carstream-android-auto>
- [T15] AA Phenotype Patcher (archived): <https://github.com/Eselter/AA-Phenotype-Patcher>
- [T16] AA AIO Tweaker: <https://github.com/shmykelsa/AA-Tweaker>
- [T17] AAAppsInstaller: <https://github.com/Eselter/AAAppsInstaller>
- [T18] aa-proxy-rs: <https://github.com/aa-proxy/aa-proxy-rs>
- [T19] BGR, "3 Apps You Can Sideload On Android Auto", 2026-08-12: <https://www.bgr.com/2231215/apps-you-can-sideload-on-android-auto/>
- [T20] GitHub repository lists (dates of the last push): <https://api.github.com/users/shmykelsa/repos>, <https://api.github.com/users/Eselter/repos>, <https://api.github.com/users/thekirankumar/repos>

Law:

- [L1] Idaho Code 49-1401A: <https://legislature.idaho.gov/statutesrules/idstat/Title49/T49CH14/SECT49-1401A/>
- [L2] Utah Highway Safety Office, distracted driving: <https://highwaysafety.utah.gov/driver-behavior/distracted-driving/>
- [L3] Utah Code 41-6a-1716 (text not readable by the tool): <https://le.utah.gov/xcode/Title41/Chapter6A/41-6a-S1716.html>

Apple:

- [P1] CarPlay for developers: <https://developer.apple.com/carplay/>

Related reports in this repository:

- `docs/rebuild/code/android.md`, sections 5 and 6.
- `docs/rebuild/research/mobile.md`, question 8 and section 8.

## Verification

Verification date: 2026-11-14. A second agent wrote this section. It did not write sections 1 to 10.

### Method and limits

- I opened the primary source of each claim directly. I compared the source text with the claim.
- The web search tool refused each search. The shared search budget of this workflow run was at its limit. I completed 0 searches.
- So the "extended" search step was not possible. I found no independent second source for the third-party claims.
- For claims 8, 9 and 10, I read the project pages and the GitHub API data directly.
- I did not test an app on a phone or in a car.
- I examined only the 10 claims in the table. I did not examine the other facts of the report, for example the statutes and the BGR article.

### Verdicts

| No. | Claim (short form) | Verdict | Evidence URL |
|---|---|---|---|
| 1 | "Unknown sources" applies to media, messaging-notification and parked apps. It does not apply to Car App Library apps. A real vehicle needs an install from a trusted source. | Confirmed | <https://developer.android.com/training/cars/testing> |
| 2 | Internal app sharing and internal testing have no form factor review. Closed testing has a non-blocking review. Open testing and production have a blocking review. | Confirmed | <https://developer.android.com/training/cars/distribute> |
| 3 | Android Auto categories: media, messaging, navigation, POI, IoT, weather, and games while parked. Video and browser apps are for Android Automotive OS only. | Confirmed | <https://developer.android.com/training/cars> |
| 4 | A POI app can use `PlaceListMapTemplate` (host map) and `MapWithContentTemplate` (app map) with `androidx.car.app.MAP_TEMPLATES`. | Confirmed | <https://developer.android.com/training/cars/apps/poi> |
| 5 | A maximum of 5 templates for one task. The host shows an error message and closes the app on the next template. The three refresh conditions of `PlaceListMapTemplate`. | Confirmed | <https://developer.android.com/reference/androidx/car/app/Screen> and <https://developer.android.com/reference/androidx/car/app/model/PlaceListMapTemplate> |
| 6 | The Google Play registration fee is 25 USD one time. Internal testing has no access requirement and a maximum of 100 testers. | Confirmed | <https://support.google.com/googleplay/android-developer/answer/6112435>, <https://support.google.com/googleplay/android-developer/answer/9845334>, <https://support.google.com/googleplay/android-developer/answer/14151465> |
| 7 | Parked apps run on the car screen only with Android 15 or later. Only games are supported. Android Auto exits the app when it detects vehicle motion. | Confirmed | <https://developer.android.com/training/cars/platforms/android-auto> and <https://developer.android.com/training/cars/parked/auto> |
| 8 | A community analysis of Android Auto 17.7 lists four conditions that let a sideloaded projection app show. It is not a Google source. | Confirmed (the source says this) | <https://github.com/AndreyPavlenko/Fermata/issues/846> and <https://github.com/AndreyPavlenko/Fermata/discussions/847> |
| 9 | Fermata Auto was not visible from 2026-06-19 (Android Auto 17.1). Fermata 2.0.2 (2026-08-18) disabled the full-screen mirror because of Android Auto 17.3. | Confirmed | <https://github.com/AndreyPavlenko/Fermata/issues/773> and <https://api.github.com/repos/AndreyPavlenko/Fermata/releases> |
| 10 | AAAD 2.8.5 has the date 2026-06-17. AAAD needs no root. Its README names the five apps. Its wiki gives the Android Auto downgrade steps. | Confirmed for the facts. The match with the owner's memory is not verifiable without the owner. | <https://api.github.com/repos/shmykelsa/AAAD/releases>, <https://github.com/shmykelsa/AAAD>, <https://github.com/shmykelsa/AAAD/wiki/How-to-downgrade-Android-Auto> |

No claim is refuted. No claim needs a correction.

### Notes for each claim

- Claim 3: the category table also lists two "labs" categories for Android Auto: templated messaging and calling. Templated media apps are in an early access program.
- Claim 4: `MapWithContentTemplate` also needs the permission `androidx.car.app.ACCESS_SURFACE` to draw the map. Source: <https://developer.android.com/training/cars/apps/library/draw-maps>. Section 4, Q1 of the report already states this.
- Claim 5: a fourth refresh case exists. `ConstraintManager.isAppDrivenRefreshEnabled()` needs Car API level 6. If it returns true, a list refresh is not a step. Source: <https://developer.android.com/reference/androidx/car/app/constraints/ConstraintManager>. Section 4, Q7 of the report already states this.
- Claim 8: issue 846 has the date 2026-10-15. Its author examined Android Auto 17.7.666914 on a OnePlus 12. I did not verify the analysis itself.
- Claim 8: the analysis gives "your own build on an internal test track" as an example of the Play library condition. This agrees with option A.
- Claim 9: issue 773 has 133 comments and is open. One user reported on 2026-08-25 that Fermata Auto showed again with Android Auto 17.3.662874.
- Claim 10: the AAAD README says "No root needed". It says that the method "can fail anytime if Google applies changes to Android Auto".
- Claim 10: the free AAAD version permits 1 download each 30 days. The README does not contain the word "Shizuku".
- Claim 10: the Fermata procedure with KingInstaller also agrees with the owner's memory (uninstall, then install a special APK). The owner must name the app.

### New facts that change the plan for option A

1. Target API level. Google Play says: "New apps and app updates must target Android 16 (API level 36) or higher to be submitted to Google Play". The date of this rule is 2026-08-31.
   - Source: <https://support.google.com/googleplay/android-developer/answer/11926878>.
   - The page gives one exception: permanently private apps for one organization. It does not name the internal testing track as an exception.
   - The current build has `targetSdk = 34` (`scout/android/app/build.gradle.kts:14`). So the rebuilt Android app must target API level 36.
   - This answers open question 6.
2. Closure of inactive developer accounts. Google closes an account that is more than one year old in two cases.
   - Case 1: the account "has never submitted an app for review".
   - Case 2: the apps have less than 1,000 lifetime installs, the contact email and phone number are not verified, and the owner did not use Play Console in the last 180 days.
   - Google does not refund the registration fee after a closure.
   - To prevent a closure, the page gives two tasks: verify the contact email and phone number, and upload an app bundle or APK. The page names internal testing as a permitted track for this upload.
   - The page does not say clearly if an app that is only on the internal track is "submitted for review". This point stays open.
   - Source: <https://support.google.com/googleplay/android-developer/answer/11605267>.
   - This answers open question 7 in part. The cost "25 USD one time" is correct only while the account stays active.
3. Automatic list update while the car moves. This is the largest function risk of option A.
   - If `isAppDrivenRefreshEnabled()` returns false, a list with new row titles is a new step. The fifth step is the limit.
   - Then the list changes only after a tap on the refresh button, or after a start from a notification.
   - I found no source that names the Android Auto versions that return true. Only a test on the Desktop Head Unit and in the car shows this.
4. Proof for the internal testing path in a real car.
   - Google's testing page states this path. The community analysis in claim 8 agrees with it.
   - One user in Fermata issue 717 says that an app from internal testing shows in Android Auto. The comment gives no details.
   - I found no detailed report of a self-built template app from internal testing in a real car.

### Decision on the recommendation

The recommendation stays correct. Option A is the only path that uses documented functions for a real car. Add these conditions:

1. Build the Android app with target API level 36.
2. Verify the contact email and phone number in Play Console. Upload a build to the internal track and use Play Console one time or more each 180 days.
3. Test `isAppDrivenRefreshEnabled()` on the Desktop Head Unit and in the car before the plan promises an automatic list update.
4. If that test returns false, use the refresh button and the car notifications as the update method.
5. Keep option B first and option C as an experiment only. The 2026 failure reports in claim 9 support this.
