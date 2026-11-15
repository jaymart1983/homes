# AI-12a and AI-12b: tests T-A1, T-C1 and T-O1 (owner)

Rules: `docs/rebuild/design/subsystem-area-intel.md` sections 8.4, 10 and 12 (items 7 and 8). Kit script: `scout/ops/tests/owner/area_intel_eval.py`. Record file: `docs/rebuild/research/area-intel-tests.md`.

## 1. Summary

| Test | Package | Who | Time | What it decides |
|---|---|---|---|---|
| T-A1 | AI-12a | Owner taps the report button. The worker sends the requests. | 10 minutes on each of 2 days | Live route or `off` for each government host |
| T-C1 | AI-12b | Owner and wife | 30 minutes | Default cluster preset and values |
| T-O1 | AI-12b | Owner | 1 hour | False-open rate for each region, Foursquare vote or not |

All requests go to free government GIS hosts through the `worker`. No request goes to a listing portal or a permit portal.

## 2. T-A1: area report hosts (AI-12a)

Before you start:

1. AI-4 to AI-8a are deployed. The area report providers are enabled in the Jobs page.
2. Do not start a bulk import (parcel points B3, Overture or OSM) during the 2 test days. The export reads all requests to the report hosts.
3. Select 10 listings: 2 in each listing area. Use a different listing on each day.

| Area | Day 1 | Day 2 |
|---|---|---|
| Salt Lake City | 1 listing | 1 listing |
| Other Salt Lake County city | 1 listing | 1 listing |
| Lehi | 1 listing | 1 listing |
| Boise | 1 listing | 1 listing |
| Other Ada County city (Meridian, Eagle, Kuna, Star or Garden City) | 1 listing | 1 listing |

Steps on each day:

1. Write down the start time with the time zone, for example `2026-12-01 09:00-07`.
2. Open each listing of the day in the Scout app. Tap "Request area report". Wait for the report state `done` or `partial` before the next tap.
3. If a report shows a layer as `blocked`, do not tap again for that area. Continue with the next area.

After day 2:

1. On the server, export the ledger of the 2 days:

   ```
   cd /mnt/user/appdata/scout/owner-tests
   /mnt/user/appdata/scout/ops/dc.sh exec -T db psql -X -U scout -d scoutguide -v ON_ERROR_STOP=1 \
     -v from='<day 1 start>' -v to='<day 2 end>' < sql/t-a1-export.sql > t-a1-ledger.csv
   ```

2. Copy `t-a1-ledger.csv` to `~/scout-tests/ai12/` on the Mac.
3. Evaluate:

   ```
   cd <repository>/scout
   uv run --locked python ops/tests/owner/area_intel_eval.py ta1 ~/scout-tests/ai12/t-a1-ledger.csv \
     --reports 10 --days 2 --out ~/scout-tests/ai12/t-a1.md
   ```

Expected result for each host:

| Result | Decision (section 8.4) |
|---|---|
| PASS: each request HTTP 200 | Keep the live route for this host. |
| FAIL: one HTTP 403 or 429 | Stop the test on this host. Pause the provider. Retry once after 7 days with one request. If it fails again, set its layers to `off` and show the agency link. |
| CHECK: 2 or more errors or timeouts | Retry these layers on the next day with backoff. If they fail again, set them to `off`. Write the reason in `state_note`. |
| FAIL "limit" | A host got more requests on one day than its limit in section 8.1. Tell the lead agent. |

Each host also needs a check of the ArcGIS `error` object (HTTP 200 with an error). The ledger does not store it. Open the report source list in the app. A layer with outcome `error` and HTTP 200 counts as an error for this rule.

No result of this test starts a weekly or nightly import.

## 3. T-C1: cluster preset (AI-12b)

Before you start:

1. AI-11b is deployed. AI-11a wrote the measured density of each cluster of "Your rule" and "Suggested" in the 6 test areas into `docs/rebuild/research/area-intel-tests.md`. Read that table first.
2. Use a phone or a computer with the Scout map.

Steps (with your wife):

1. Open the map. Turn on the cluster layer.
2. For each area below, look at the clusters of "Your rule". Then look at the clusters of "Suggested".
   - 9th and 9th
   - Sugar House
   - downtown Salt Lake City
   - a Fort Union strip
   - Lehi Main Street
   - Hyde Park in Boise
3. For each area, note which preset matches the places that you think of as a walkable group.
4. Select the default preset.
5. Select the minimum place count (3 or more).
6. Select the homes test: "Any homes" (count), "Homes per acre" (density) or "Off". For "Homes per acre", select the value (0 to 20).
7. Select whether chains count.
8. Check and write the values:

   ```
   cd <repository>/scout
   uv run --locked python ops/tests/owner/area_intel_eval.py tc1 --preset suggested --min-count 4 \
     --res-mode density --min-units-acre 3 --chains exclude \
     --area "9th and 9th" --area "Sugar House" --area "downtown Salt Lake City" \
     --area "Fort Union strip" --area "Lehi Main Street" --area "Hyde Park Boise" \
     --seed-out ~/scout-tests/ai12/t-c1-seed.json --out ~/scout-tests/ai12/t-c1.md
   ```

   Use `--preset your_rule` or `--res-mode count --min-res-units 1` if that is your choice.

Expected result: exit code 0. The file `t-c1-seed.json` holds the values. Give it to the lead agent. Work package AI-12b writes the values into the seed data.

## 4. T-O1: open status (AI-12b)

Before you start: PLC-01, PLC-02 and AI-10 are deployed. The places are loaded.

1. On the server, make the check sheet. The same seed gives the same 60 places:

   ```
   cd /mnt/user/appdata/scout/owner-tests
   /mnt/user/appdata/scout/ops/dc.sh exec -T db psql -X -U scout -d scoutguide -v ON_ERROR_STOP=1 \
     -v seed=1 < sql/t-o1-sample.sql > t-o1-sheet.csv
   ```

2. Copy `t-o1-sheet.csv` to the Mac. Open it in a spreadsheet app.
3. For each place, check the status on your phone (Google Maps or a visit).
4. Write `open`, `closed` or `unknown` in the column `check_result`. Use `unknown` only if you cannot find the place.
5. For each closed place, also tap "Mark closed" in the Scout app.
6. Save the sheet as CSV.
7. Evaluate:

   ```
   cd <repository>/scout
   uv run --locked python ops/tests/owner/area_intel_eval.py to1 ~/scout-tests/ai12/t-o1-sheet.csv \
     --round 1 --out ~/scout-tests/ai12/t-o1.md
   ```

Expected result for each region (design value 10 %):

| Result | Decision |
|---|---|
| 10 % or less closed | Keep the current votes. |
| More than 10 % closed, round 1 | Enable Foursquare as a third vote for this region. For Boise this needs owner action 3.8 (a free Hugging Face account, your yes). Then repeat steps 1 to 7 with `-v seed=2` and `--round 2`. |
| More than 10 % closed, round 2 | The map shows "Open status: low confidence" for this region. |

## 5. Record table

Copy into `docs/rebuild/research/area-intel-tests.md`, with the kit tables below it:

| Test | Dates | Value | Decision |
|---|---|---|---|
| T-A1 reports | | _ reports over _ days | |
| T-A1 hosts | | (kit table) | live / paused / off for each host |
| T-C1 default preset | | your_rule / suggested | |
| T-C1 values | | min count _, homes test _, value _, chains _ | Seeded by AI-12b: yes / no |
| T-O1 Salt Lake County | | _ closed of _ checked (_ %) | |
| T-O1 Boise area | | _ closed of _ checked (_ %) | |
| T-O1 round 2 (if any) | | | Foursquare / low confidence |
