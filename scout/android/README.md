# Scout Android scaffold (nav + leg-relay)

Open in Android Studio. This module is the **navigation engine + Android Auto
advance notification**, not the full app UI yet.

## The leg-relay, end to end
1. App calls `BackendClient.planMostHouses(...)` → gets an `Itinerary` (Valhalla-
   optimized master route, uncapped stops).
2. `LegRelayService` (foreground, "all the time" location) starts the first leg
   via `NavHandoff` (`google.navigation:` → Google Maps drives it on Android Auto).
3. On arrival (within `ARRIVAL_RADIUS_M` of the stop) the service calls
   `/relay/arrived`; the backend returns the next `AdvanceEvent`.
4. `CarAdvanceNotifier.showAdvance(...)` posts the **Android Auto advance
   notification** (`CarAppExtender`) with a "Navigate" action; tapping it fires
   the next leg. (A notification PendingIntent is an allowed background activity
   start, which is why advance is one tap rather than fully automatic.)

## To make it run
- Add a Google Maps Platform key with the **Navigation SDK** enabled and wire
  `GoogleNavProvider` (in-app phone turn-by-turn). Free tier ≈ 1,000 dest/month.
- Grant Location ("Allow all the time") + POST_NOTIFICATIONS at runtime.
- Set the backend base URL to your tailnet address (e.g. `http://100.x.y.z:8000`).
- Merge `AndroidManifest.xml` + `app-build.gradle.kts` + `res/values/automotive_app_desc.xml`.

## Test the AA notification WITHOUT a drive
With the backend running, `POST /notify/test-advance` (or subscribe the phone's
ntfy app to `scout-advance`) to surface the advance notification and verify it
appears on the head unit and that "Navigate" launches Maps.

## Known unknown to validate early
How the advance notification renders/behaves on the Android Auto screen **while
Google Maps is actively navigating** — prototype on your real head unit before
building more on top of it.
