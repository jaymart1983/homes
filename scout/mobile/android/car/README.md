# Scout car app (AA-01)

An Android Auto point-of-interest app inside the Android shell `net.scoutguide.app`. Kotlin, Android for Cars App Library 1.7.0. Owner steps: `docs/rebuild/runbooks/aa-01-android-auto.md`.

## Parts

| File | Function |
|---|---|
| `ScoutCarAppService.kt` | `CarAppService` (category POI) and the session. Records the result of `isAppDrivenRefreshEnabled()`. |
| `CarScreens.kt` | Nearby (`PlaceListMapTemplate`), Layers (`ListTemplate`), Detail (`PaneTemplate` with "Navigate" and "Later"). |
| `CarController.kt` | State of one session. Starts requests, holds or shows a new list, picks alerts. |
| `DrivePolicy.kt` | `MoveGate` (one request for each 200 m), `AlertLimiter` (one alert each 60 seconds), `ListUpdatePolicy`. |
| `NearClient.kt` | The only request: `GET https://app.scoutguide.net/api/near`. No redirect. The token is in the header. |
| `NearModel.kt` | Parser of the response. Text of the server is data only. |
| `CarText.kt` | Row text, marker label (3 characters), detail rows, the `geo:` URI. |
| `PairLink.kt`, `PairActivity.kt` | Setup screen on the phone. Reads the car code from the QR link, the phone link or a paste. |
| `CarStorage.kt` | The car code, encrypted with an Android Keystore key. Plain values: layer, alert list, host test record. |
| `CarLocation.kt` | Phone position while the car session exists. No foreground service. |
| `CarNotifier.kt` | Car alert, "Later" notification, setup notification. |

## Rules

- The car app sends no request to another host and shows no photo and no web content.
- The car code has the scope `near:read`. The server answers 403 on each other route (`scout/scout/auth/device_tokens.py`).
- The app does not store the position and does not write it to a log.
- The server removes the query string of `/api/near` from its access log (`PositionLogFilter` in `scout/scout/api/near.py`).
- The app sends no radius. The server uses the radius of the layer (`DEFAULT_RADIUS_M` in `scout/scout/api/near.py`).
- A host without app-driven refresh gets a new list only after the refresh button (`ListUpdatePolicy`).

## Test

```sh
scout/mobile/android/scripts/check-android.sh     # car unit tests, Robolectric screen tests, lint, debug APK
```

CI runs the static checks in `scout/tests/mobile_android/test_android_car.py`.
