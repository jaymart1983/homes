# Legacy import report (P0-05)

This file is the reject report of the legacy import (PLAN.md section 12.2 step 9, section 12.3).

- The owner runs the import on Unraid with `scout/ops/runbooks/db-cutover.md`.
- `scout/db/migrate_legacy/report.sql` writes the report. Step 9 of the runbook saves it as `legacy-import-report-<date>.md`.
- The owner pastes that report into the section "Live run" below.
- The report holds counts, reasons, old IDs and new user names only. It holds no address, no e-mail address, no password hash and no portal image URL.

Status: the live run has not happened. CI ran the SQL on a fixture copy of the old tables (section 3).

## 1. Files

| File | Runbook step | Purpose |
|---|---|---|
| `scout/db/migrate_legacy/legacy_schema.sql` | 6 | Moves the copied old tables into the schema `legacy`. Only `scout_owner` can read it. Stops if `secrets` or `api_tokens` is present. |
| `scout/db/migrate_legacy/postgis_update.sql` | 7 | `ALTER EXTENSION ... UPDATE` for each PostGIS extension in one database, then checks `postgis_full_version()`. |
| `scout/db/migrate_legacy/import.sql` | 9 | The import in one transaction, as `scout_owner`. It includes the files below in this order. |
| `preflight.sql` | 9 | Checks the database state and the listing count. Makes `legacy.import_log`, `legacy.import_field_reject` and one `jobs.run` row. Refuses a second run. |
| `helpers.sql` | 9 | Temporary functions: number and date parse, the portal image URL scrub, the Utah outline, the city area lookup. |
| `listings.sql` | 9 | `listings` to `core.listing`, `core.listing_external_id`, `core.listing_photo` and `raw.record` (L13). |
| `listing_events.sql` | 9 | Change rows of `listing_snapshots` to `core.listing_event`. |
| `campgrounds.sql`, `events.sql`, `news.sql` | 9 | Old rows to `core.place`, `core.event` and `core.news_item`, each with a `raw.record`. |
| `users.sql`, `settings.sql` | 9 | Old users to `auth.app_user`. Old settings to `ops.setting` (no key moves in phase 0). |
| `finish.sql`, `checks.sql` | 9 | Closes the job run. Runs 21 checks. A failed check rolls back the full import. |
| `scout/db/migrate_legacy/report.sql` | 9 | Writes this report as Markdown. |
| `scout/db/tests/p0_05_legacy_import_test.sh` | CI | Runs runbook steps 5 to 9 on a fixture copy and checks the known results. |

## 2. Rules

### 2.1 Listings (13,132 rows)

| Rule | Value |
|---|---|
| Move | The point is inside Ada County (`core.area` `id-ada-county`) and the price is unknown or from 225,000 to 1,200,000 USD. |
| Unknown price | `price` is NULL or 0 or less. The row gets `list_price = NULL`, so `price_known = false`. |
| Each moved row | Status `unknown`. `in_band = true`. Source `legacy-redfin` or `legacy-zillow`. The API shows "data from before 2026-11-03" for each `legacy-*` source. `status_detail` keeps the old status as "Old status: ...". |
| Archive | A point outside Ada County (`outside_ada_county`). A known price outside the band (`price_outside_band`). |
| Reject (archived) | No point (`no_point`). An ID that is not `redfin:<digits>` or `zillow:<id>` (`unknown_id_format`). No street address (`no_street_address`). |
| External ID | Scheme `redfin`, external ID = the digits of the old ID, `portal_path` = the path of `details.listing_url` (a path, never fetched). Zillow rows get none, because the scheme list has no `zillow`. |
| Photo | A thumbnail on `ssl.cdn-redfin.com` with a `/photo/` path becomes `core.listing_photo` `seq 0` (`http://` becomes `https://`). Each other thumbnail is dropped. |
| Raw record | One `raw.record` with `external_id` = the old ID and the old row as `payload`. Each portal image URL in the payload becomes `[portal image URL removed]`. |
| Facts | `details.facts`: `year_built`, `lot_sqft`, `hoa` (to USD each month), `list_date`, `property_type` (to the controlled list). `details.agent` to `listing_agent`. A bad value becomes NULL and a field reject. |
| City | `city_area_id` = the smallest city or township area that holds the point. |

### 2.2 Other tables

| Old table | Rule |
|---|---|
| `listing_snapshots` | Only snapshots of moved listings. The first snapshot gives `listed` (the first observation in the old app, not the list date). A changed price gives `price_change`. A changed status gives `status_change`. |
| `campgrounds` | Move a point inside Utah within 100 miles of Salt Lake County or Lehi, or a point inside Ada County. Archive each other row (Idaho outside Ada County, other states, Utah farther than 100 miles). The derived meta values and `preview_image_url` are dropped. |
| `events` | Move an event inside Ada County that ends (or, with no end, starts) at the cutover time or later. |
| `news_items` | Move a row of the last 90 days whose old location point is inside Ada County. Two rows with one URL give one row. |
| `users` | Move with the Argon2 password hash. `is_admin = true` gives `admin`, each other user `member`. The user name is the part of the e-mail address before "@". TOTP does not move. No `raw.record`, because `raw` is readable by the explorer. |
| `app_settings` | No key moves. The phase 0 app reads no old key. |
| `secrets`, `api_tokens`, n8n tables, other old tables | Never copied into `scoutguide`. They stay in the old database (30 days) and in the archive dump. |

### 2.3 Assumptions and limits

- The live definition of `users` exists only in the live database (`code/db-schema.md` D1). The SQL reads `email`, `pw_hash` and `is_admin` (the old code uses them) and `created_at` if present.
- "Utah" means inside a fixed outline of the state borders (42.0 N, 111.047 W and 41.0 N for the Wyoming corner, 109.041 W, 37.0 N, 114.053 W). The error is less than 1 km near a border (estimate). The seed files have no state polygon.
- The 101 old Zillow rows keep their facts. They have no photo and no external ID (subsystem-listings.md section 4.8).
- The SQL reads `details.listing_url`, `details.agent` and `details.facts`. Other keys of `details` stay in the raw record only.
- The scrub removes each token that names `zillowstatic.com`, `cdn-redfin.com` or `rdcpix.com`, and each image file URL on a portal domain. Listing page URLs (for example `https://www.redfin.com/ID/Boise/...`) stay as text.

## 3. CI fixture run (2026-11-14)

Test: `scout/db/tests/p0_05_legacy_import_test.sh` on `postgis/postgis:16-3.6` (amd64), with the old superuser `scout` and the old database `scout`.

The fixture (`scout/db/tests/fixtures/legacy_v1/`) is synthetic. It has 13,132 listings like the live table: 18 hand-made rows with known results, and generated rows (every third row in Canyon County, prices that cycle through NULL, 0, in-band and out-of-band values, thumbnails on Redfin, Zillow and realtor.com hosts). The other tables have 2 to 8 hand-made rows each.

Result: the test passed. All 21 import checks passed. Each hand-made row gave the expected action, reason and values. The refusal cases passed:

- A wrong listing count stops the import, and nothing changes.
- A second run of `legacy_schema.sql` or `import.sql` stops.
- `scout_app`, `scout_worker`, `scout_explorer` and `scout_readonly` cannot read `legacy.listings`.
- `checks.sql` fails on an injected `zillowstatic.com` URL, an injected point outside Ada County and an injected out-of-band price.
- The old superuser password fails after the change. The new password works.
- The P0-03, L1 and P0-04 database checks still pass after the import.

| Old table | Read | Moved | Archived | Of the archived: rejects |
|---|---:|---:|---:|---:|
| `app_settings` | 2 | 0 | 2 | 0 |
| `campgrounds` | 8 | 3 | 5 | 1 |
| `events` | 8 | 4 | 4 | 2 |
| `listings` | 13132 | 6254 | 6878 | 4 |
| `news_items` | 8 | 3 | 5 | 2 |
| `users` | 2 | 2 | 0 | 0 |
| `listing_snapshots` | 52463 | 16240 change events | 27482 | 0 |

Listing rule check: moved plus archived listings = 13132. Old listings = 13132.

| Item | Rows |
|---|---:|
| Moved listings with a known price | 3755 |
| Moved listings with no known price (price_known = false) | 2499 |
| Moved Redfin rows with core.listing_external_id | 6205 |
| Moved Zillow rows (facts only, no photo, no external id) | 49 |
| Thumbnails kept as core.listing_photo seq 0 | 1563 |
| Thumbnails dropped (not a Redfin /photo/ URL) | 3124 |

The import took about 2 minutes on the test computer (amd64 emulation on Apple silicon). The live table `listing_snapshots` has 626,060 rows, about 12 times the fixture.

## 4. Live run

Paste the output of `report.sql` (runbook step 9) here. Then fill in the table.

| Item | Value |
|---|---|
| Date of the cutover | |
| Import checks | 21 OK, 0 FAILED |
| Listings read, moved, archived | |
| Rollback test count (runbook step 10) | |
| Users with `password hash moved: false` (new password set after P0-08b) | |
