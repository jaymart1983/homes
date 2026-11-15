# P0-07 phone check (owner)

Do this check after the live deploy (P0-08b). Use the wife's iPhone and the owner's Android phone. The automated tests ran in Chromium at 390 pixels. They did not run in Safari or in a phone web view.

## Before you start

- The file `/mnt/user/appdata/scout/tiles/ut_id.pmtiles` exists (owner action 0.16).
- Each phone can open `https://app.scoutguide.net`.

## Steps on each phone

1. Open `https://app.scoutguide.net` in the browser (Safari on the iPhone, Chrome on Android).
2. Log in with the password and the authenticator code.
3. Make sure that the bottom bar shows Map, Plan, Mail, Feed and More.
4. Make sure that the page does not move left or right when you drag it sideways.
5. On the Map, make sure that the basemap, the listing points and the campground points show.
6. Make sure that the note "Listings: data from before 2026-11-03" shows.
7. Tap a listing point. Make sure that the panel shows text only, with no photo.
8. Tap "Boise", then "Utah". Make sure that the map moves.
9. Go to More, then Settings. Set the theme to Dark, then to System.
10. In Settings, set Basemap to "Local file only". Go to Map and reload the page. Make sure that the basemap shows and that the note "The map uses the local basemap file." shows. Set Basemap back to the first option.
11. Put the browser in the background for 5 minutes, or lock the phone. Open the browser again. Make sure that the map draws again. A blank map is a failure.
12. Go to More, then Data. Select the table `listing`. Make sure that no cell is a link and that no cell shows an image.

## Record

Write the result of each step in `docs/rebuild/phase-0-record.md`, with the phone model and the browser version. If a step fails, write what you saw and take a screenshot.
