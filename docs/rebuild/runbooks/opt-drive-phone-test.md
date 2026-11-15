# OPT-DRIVE phone test (owner)

Do this test only after all of these conditions are true:

1. MOB-01 (foreground "Drive with me") passed its drive test.
2. MOB-02 (iPhone shell) runs from TestFlight on the wife's iPhone.
3. The owner said yes to the optional part "background drive mode and a CarPlay Live Activity".
4. The owner read the Utah and Idaho phone-use statutes. A passenger operates the phone.

The design note is `docs/rebuild/design/opt-drive.md`. The code steps are in `scout/mobile/optional/drive-live-activity/README.md`.

## A. Build with the switches on

1. On the Mac, run `scout/mobile/optional/drive-live-activity/check.sh`. Make sure that it shows "All parity checks passed."
2. Do the steps of the README to add the files to the Xcode project.
3. In `App/Info.plist`, set `ScoutDriveBackgroundEnabled` to `true`. Keep `ScoutDriveNativeFallbackEnabled` at `false`.
4. Build the web app with `VITE_SCOUT_DRIVE_BACKGROUND=1` and deploy it to the test origin. Do not deploy this build to the main site before step E.
5. Upload a TestFlight build and install it on the iPhone.

## B. Settings

1. Open Scout. Go to More, then Settings.
2. Make sure that the card "Drive with me in the background" shows.
3. Turn on "Continue Drive with me when the screen is locked".
4. Turn on "Show the nearest listings on the Lock Screen and in CarPlay".
5. Make sure that "App switch: on" shows.
6. Open the same page in Safari. Make sure that the card says that the option needs the Scout iPhone app.

## C. Parked test

1. Park in a street with listings near you.
2. Open the Map and tap Drive. Accept the location and notification requests.
3. Make sure that a Live Activity shows on the Lock Screen and in the Dynamic Island.
4. Lock the phone. Make sure that the blue location indicator shows.
5. Tap Stop. Make sure that the Live Activity goes away and the blue indicator stops.

## D. Test drive (passenger operates the phone)

1. Start Drive. Lock the phone.
2. Drive for 20 minutes through an area with new listings.
3. Make sure that a notification comes for a new nearby listing. Count the notifications. Two notifications must have 60 seconds or more between them.
4. Tap one notification. Make sure that Scout opens the listing.
5. Connect the iPhone to CarPlay (iOS 26 or later). Make sure that CarPlay Dashboard shows the Live Activity with the nearest listing.
6. Make sure that the CarPlay view shows text only and no photo.
7. Open a navigation app for 10 minutes. Make sure that notifications continue.
8. Tap Stop.

## E. Record

Write these results in `docs/rebuild/phase-7-record.md`:

1. The iPhone model and the iOS version.
2. The number of notifications and whether each one was a correct listing.
3. Whether notifications came while the phone was locked for more than 5 minutes. If none came, the web code stops in the background. Then the native fallback is necessary (section F).
4. Whether CarPlay showed the Live Activity.
5. The battery use for the 20 minutes (Settings, Battery).
6. Your view of the values marked "estimate" in the design note section 5: alert radius, time between alerts, "new" days.

## F. Native fallback (only when step E.3 shows no notification)

1. Make sure that AA-01 is done: `GET /api/near` exists and the iPhone has a `near:read` token.
2. Make sure that the response form agrees with section 7 of the design note.
3. Set `ScoutDriveNativeFallbackEnabled` to `true`. Build again.
4. Repeat section D. Record the result.

## Stop rule

If a notification or the Live Activity draws the driver's attention, stop the test. Turn off the person switch on each phone. Set `ScoutDriveBackgroundEnabled` back to `false` in the next build.
