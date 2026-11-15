# Background drive mode and CarPlay Live Activity (OPT-DRIVE skeleton)

This folder holds the iPhone code skeleton of the optional part "background drive mode and a CarPlay Live Activity" (PLAN.md section 13.9). The design note is `docs/rebuild/design/opt-drive.md`. The owner test is `docs/rebuild/runbooks/opt-drive-phone-test.md`.

The code is **not in an Xcode project yet**. The iPhone shell (MOB-02, phase 6) creates `scout/mobile/ios/`. After MOB-02 and an owner yes, a person copies these files into that project with the steps below.

Each switch is off by default:

| Switch | Where | Default |
|---|---|---|
| Build switch | `VITE_SCOUT_DRIVE_BACKGROUND=1` at the web build | Off |
| Native switch | Info.plist `ScoutDriveBackgroundEnabled` | `false` |
| Native fallback | Info.plist `ScoutDriveNativeFallbackEnabled` | `false` |
| Person switch | Settings, "Drive with me in the background", on each phone | Off |

## Files

| File | Target | Content |
|---|---|---|
| `Shared/ScoutDriveAttributes.swift` | App and widget extension | Live Activity data. Same keys as `DriveActivityState` in `scout/web/src/lib/drive-background/types.ts`. |
| `App/ScoutDrivePlugin.swift` | App | Capacitor plugin `ScoutDrive`: location session, local notifications, Live Activity, ack, native fallback. |
| `App/ScoutDriveRules.swift` | App | Swift copy of the web alert rules for the native fallback. |
| `App/ScoutNearClient.swift` | App | `GET /api/near` client for the native fallback. The response form is an assumption until AA-01. |
| `Widget/ScoutDriveLiveActivity.swift` | Widget extension | Lock Screen, Dynamic Island and small (CarPlay, watchOS) views. Text only. |
| `Widget/ScoutDriveWidgetBundle.swift` | Widget extension | Entry point of the extension. |
| `Info.plist.fragment.xml` | App | Info.plist keys. |
| `Tests/main.swift`, `check.sh` | None | Mac check: parse each file and compare the Swift rules with the web rule values. |

## Steps to add the code to the MOB-02 project

1. Open `scout/mobile/ios/App/App.xcworkspace` in Xcode.
2. Add `Shared/ScoutDriveAttributes.swift` and the three `App/*.swift` files to the target "App".
3. Select File, New, Target, "Widget Extension". Name it `ScoutDriveWidget`. Clear "Include Configuration App Intent". Select "Include Live Activity".
4. Delete the sample files that Xcode made in the new target.
5. Add `Widget/*.swift` and `Shared/ScoutDriveAttributes.swift` to the target `ScoutDriveWidget`.
6. Set the deployment target of `ScoutDriveWidget` to iOS 18.0. The small family (CarPlay) needs iOS 18 APIs. CarPlay shows a Live Activity from iOS 26.
7. Merge the keys of `Info.plist.fragment.xml` into `App/Info.plist`. Keep both Scout switches `false`.
8. Register the plugin in the bridge view controller of MOB-02:

   ```swift
   import Capacitor

   class MainViewController: CAPBridgeViewController {
       override func capacitorDidLoad() {
           if #available(iOS 17.0, *) {
               bridge?.registerPluginInstance(ScoutDrivePlugin())
           }
       }
   }
   ```

9. In the notification delegate of MOB-02, open `userInfo["scoutPath"]` (for example `/l/123`) in the web view when the person taps a drive notification.
10. Build and run on the iPhone. Then do the runbook `docs/rebuild/runbooks/opt-drive-phone-test.md`.

## Mac check

`./check.sh` parses each Swift file and runs the parity check of the fallback rules. It needs `swiftc` only. It cannot compile the plugin or the widget, because they need the iOS SDK of Xcode.
