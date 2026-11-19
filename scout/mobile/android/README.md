# Scout Android shell (MOB-03)

Capacitor 8.6.0 Android project for the package `net.scoutguide.app`. The shell loads `https://app.scoutguide.net` (`server.url` in `../capacitor.config.ts`). Owner steps: `docs/rebuild/runbooks/mob-03-android.md`.

## Parts

| File | Function |
|---|---|
| `app/src/main/java/net/scoutguide/app/MainActivity.java` | Registers `ScoutShellPlugin`, sets the link policy, makes the notification channels, writes the session cookie at each pause, makes the activity again when the web view renderer stops. |
| `ScoutShellPlugin.java` | JavaScript name `ScoutShell`. Adds `public/scout-shell.js` (from `../src/shell.ts`) to each page of the app origin. Sends the `appLink` event. Method `info()`. Same contract as `../ios/App/App/ScoutShellPlugin.swift`. |
| `LinkPolicy.java` | Link rules. Same rules as `../src/links.ts` and `../ios/App/App/ScoutLinkPolicy.swift`. Android adds "geo" as a system scheme and blocks `intent:`, `file:`, `content:`, `javascript:` and `android-app:`. |
| `ShellWebViewClient.java` | Uses `LinkPolicy` for link taps. A frame load without a tap stays in its frame. |
| `PushChannels.java` | Notification channels `scout_alerts` (alerts) and `scout_files` (File and AiR updates). Deletes the old `scout_mail` channel. |
| `BadgePush.java` | Badge rules: the unread notification count (the Profile button count). The count 0 removes the File and AiR notifications. |
| `app/src/main/AndroidManifest.xml` | Permissions, App Links filter (PLAN.md section 7.5), FCM defaults. No backup. HTTPS only. |
| `app/src/debug/res/xml/network_security_config.xml` | Debug builds only: HTTP to `10.0.2.2` and `localhost`. |
| `app/build.gradle` | Signing from a file outside the repository. Version code from `-PscoutVersionCode`. |
| `scripts/check-android.sh` | Local checks: unit tests, lint, debug build, signing guard, optional signed release bundle. |
| `scripts/setup-wsl-toolchain.sh` | Installs the pinned toolchain in WSL Ubuntu 24.04. |
| `scripts/release-wsl.sh` | Signed release: `.aab` for Play and universal `.apk`. The password comes from `SCOUT_ANDROID_KEYSTORE_PASSWORD`. |

The shared shell script (`../src/*.ts`) handles App Links, push taps, the last view after a restart and the resume event on both platforms. The Java code does not open links or restore views itself. This prevents a second navigation.

## Generated files

`npm run sync:android` (in `scout/mobile`) builds `www/` and copies it to `app/src/main/assets/public`. It also writes `capacitor.config.json`, `capacitor.plugins.json`, `res/xml/config.xml` and `capacitor-cordova-android-plugins/`. Git ignores these files. Run the sync before each build.

## Build and test

```sh
scout/mobile/android/scripts/check-android.sh            # unit tests, lint, debug APK, signing guard
scout/mobile/android/scripts/check-android.sh --release  # also a signed release bundle with a temporary key
```

The script needs JDK 21 and the Android SDK. CI runs only the static checks in `scout/tests/mobile_android`.

## Toolchain in WSL (Windows workstation)

`scripts/setup-wsl-toolchain.sh` installs these pinned versions (checked 2026-11-18). Each one was 7 days old or more on that day.

| Part | Version | Source and check |
|---|---|---|
| JDK 21 | Eclipse Temurin 21.0.13+9 in `~/jdk/jdk-21.0.13+9` | GitHub release of Adoptium, SHA-256 `d7f5d5cf…6d1c`. The script uses apt `openjdk-21-jdk-headless=21.0.13.0.3+1-1~24.04.1` when sudo needs no password. |
| Command-line tools | 19.0 (build 13114758) in `~/android-sdk/cmdline-tools/latest` | dl.google.com, SHA-256 `7ec96528…17ee`. Version 20 and later forward `sdkmanager` to the Android CLI, which downloads more files without a pin. |
| `platforms;android-36` | revision 2 | sdkmanager (SHA-1 from the Google repository) |
| `build-tools;36.1.0` | 36.1.0 | sdkmanager. `release-wsl.sh` uses its `apksigner`. |
| `build-tools;35.0.0` | 35.0.0 | sdkmanager. AGP 8.13.0 builds each module (also the Capacitor plugins) with it. |
| `platform-tools` | 37.0.1 | sdkmanager. It installs only the newest stable version. The script warns at a different version. |

Release build with the upload key (lead):

```sh
read -rs SCOUT_ANDROID_KEYSTORE_PASSWORD && export SCOUT_ANDROID_KEYSTORE_PASSWORD   # or the vault loader
scout/mobile/android/scripts/release-wsl.sh --keystore ~/.scout-guide/android/upload.jks \
  --google-services ~/.scout-guide/android/google-services.json
```

## Local server

A debug build can load a local dev server. Set `server.url` to `http://10.0.2.2:<port>` (emulator) in a local copy of the config and run `npx cap sync android`. Release builds permit HTTPS only. The shell script (`../src/shell.ts`) runs only on `https://app.scoutguide.net`. So links, push taps and the restore of the last view do not work with a local server.
