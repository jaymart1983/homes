# Permit portals: Salt Lake County, Lehi and Ada County (PC-6a)

Work package PC-6a. Research date: 2026-11-14. Seed file: `scout/data/permit_portals.csv`.

## 1. Summary

- Each city and area of `subsystem-property-context.md` 4.1 now has a row. Each row has a portal URL from an official city or county web page. No row has the value "not found".
- The seed also has a row for each other area in `scout/data/areas/` (Alta, Brighton, Copperton, Emigration Canyon, Kearns, Magna, White City). AI-13 can join the seed to `core.area` by the column `area_slug`.
- 27 areas have an online portal. 5 areas have no portal (Riverton, Herriman, Midvale, Alta, Garden City). These cities take a PDF form or a web form by e-mail.
- No portal has an API. Each portal is a search page or an application page. The app shows the link only (design 4.3).
- Five portals have a public permit search with no login: Salt Lake City, South Jordan, Millcreek, Lehi and Boise. The seed column `search_url` holds these links.
- Six cities and Ada County publish lists of issued permits as files (section 4). Three of them are spreadsheets. These files are not part of the current design. Section 6 lists them as a possible later source.

## 2. Method

1. For each area, I found the building department page on the official city or county site.
2. I read the links on that page and recorded the portal link that the page gives. A web search or a third-party permit guide was only a lead. No row uses a third-party page as its source.
3. Some city sites refused the automatic page reader (HTTP 403) or build the page with scripts. For these pages I used the desktop browser pane and read the links on the rendered page.
4. I opened one iWorQ search page (Millcreek) to check that a search works with no login.
5. I sent no request to a listing portal. I did not log in to any portal. I did not submit a form.

The seed column `verified = true` means: on 2026-11-14 an official city or county page linked to that portal URL. It does not mean that a person tested a search for a house. Section 7 gives the owner check.

## 3. Seed columns

The first 8 columns keep the PC-1 order. PC-6a adds 7 columns at the end.

| Column | Meaning |
|---|---|
| `city`, `state`, `county_fips` | Name of the city or area, state code, county FIPS code. Lehi is in Utah County (49049). |
| `portal_url` | The link that the panel shows ("Search permits at <city> portal"). For a city with no portal, the link of the city building page. |
| `software` | Product name. "(from the URL path)" or "(from the host name)" means that the city page did not name the product. |
| `verified` | `true` when an official page linked to `portal_url` on `verified_on`. |
| `status` | `found` (online portal), `no_portal` (form and e-mail only), `not_found` (no value used). |
| `note` | Short facts for the owner and for AI-6. |
| `area_slug` | Slug of the area in `scout/data/areas/*.geojson`. One row for each slug. The county slugs mean the unincorporated county. |
| `search_url` | A permit search page, when one exists. |
| `public_search` | `yes` (search seen with no login), `no` (no search), `unknown` (not checked). |
| `issued_report_url`, `issued_report_format` | A page with lists of issued permits, and the file format. |
| `source_url` | The official page that gave the portal link. |
| `verified_on` | Date of the check. |

## 4. Results

### 4.1 Salt Lake County and Lehi

| Area | Portal | Software | Public search | Issued-permit files |
|---|---|---|---|---|
| Salt Lake City | `aca-prod.accela.com/SLCREF` (SLCPermits.com goes here) | Accela Citizen Access | Yes, by address or permit number. The city says the portal has permits from 2007. Older: `webdme.slcgov.com/BldgPermitHistory/`. | Monthly PDF reports |
| West Valley City | `pllportal.wvc-ut.gov/portal` | "PLL" portal, vendor not named | Not checked | None found |
| West Jordan | `permit.westjordan.utah.gov/CityworksPortal-LIVE/` | Cityworks (from the URL path) | Not checked | Monthly PDFs exist in the city uploads. No list page found. |
| Sandy | `azsandy.sandy.utah.gov/SandyCWPA/` | Cityworks ("Sandy Cityworks") | None found | None found |
| South Jordan | `cityview.southjordanutah.gov/cityviewportal/` | CityView | Yes. Permit Locator: application number, address, parcel number or contact. | None found |
| Draper | `draper.onlama.com` | Onlama (from the host name) | None found | None found |
| Riverton | No portal. PDF form by e-mail. | None | No | Monthly PDF and XLSX, 2022-01 to 2026-09. Fields: permit date, description, site address, contractor, subdivision, status, valuation. |
| Murray | `murray.ut.eprocess360.com` | eProcess360 | None found. Older documents: GRAMA request. | None found |
| Taylorsville | `portal.taylorsvilleut.gov/EnerGov_Prod/selfservice` | Tyler EnerGov | Not checked | None found |
| Herriman | No account portal. Web form for each project type, then e-mail. | None | No | Monthly PDF of new permits, 2025-01 to 2026-10 |
| Millcreek | `millcreekpermit.portal.iworq.net` | iWorQ | Yes, by permit number or parcel address (checked) | iWorQ statistics dashboard |
| Cottonwood Heights | `cottonwoodheights.portal.iworq.net` | iWorQ | Not checked | Monthly PDF "Development Activity Report" (major permits only) |
| Holladay | `holladay.portal.iworq.net` | iWorQ | Not checked | None found |
| Midvale | No portal now. The city says its online form is unavailable. PDF by e-mail. | None | No | None found |
| South Salt Lake | `app05.cityworksonline.com/CLIENT_SouthSaltLakeCityUT-public/` | Cityworks (from the host name) | None found | Monthly PDF "Building Permits Issued" |
| Bluffdale | `bluffdalebuilding.portal.iworq.net` | iWorQ | Not checked | None found |
| Alta | No portal. PDF by e-mail, mail or in person. | None | No | None found |
| Unincorporated county, Magna, Kearns, White City, Emigration Canyon, Copperton, Brighton | Greater Salt Lake MSD: `app03.cityworksonline.com/CLIENT_GreaterSaltLakeMSD-Public/` | Cityworks (the MSD page names it) | None found. An account is necessary. | None found |
| Lehi | `lehibuilding.portal.iworq.net` | iWorQ | Yes. `portal.iworq.net/LEHI/permits/602`: permit number, site address, or subdivision and lot. | None found |

### 4.2 Ada County

| Area | Portal | Software | Public search | Issued-permit files |
|---|---|---|---|---|
| Boise | `permits.cityofboise.org/CitizenAccess/` | Accela Citizen Access | Yes. PDS Online `StreetSearch.aspx` searches by address with no login. It shows permits created in the last 5 years only. | PDS Online reports, PDF or Excel, for a date range |
| Meridian | `citizenportal.meridiancity.org/CitizenAccess/` | Accela Citizen Access, ProjectDox for plans | A city guide says General Search finds a permit by number. Login need not checked. | None found |
| Eagle | `eagle_permit.portal.iworq.net` | iWorQ | Not checked | Weekly reports in the city Laserfiche repository |
| Star | `staridpermit.portal.iworq.net` | iWorQ | Not checked | None found |
| Kuna | Applications: PDF by e-mail. Inspections and permit lookup: `portal.iworq.net/KUNA/permits/600`. | iWorQ | Lookup by permit number (city guide). Address search not checked. | Monthly PDF 2021 to 2026-10, yearly PDF 2006 to 2020 |
| Garden City | No portal. PDF forms. SAFEbuilt reviews the plans. Trade permits go to the Idaho Division of Building Safety. | None | No | Monthly XLSX activity reports, 2021 to 2026-10 |
| Unincorporated Ada County | `apps.adacounty.id.gov/cobra/` | COBRA (name from the URL path) | Application Tracker map (not checked) | XLS files 2005 to 2024. No 2025 or 2026 file seen. |

### 4.3 Changes to earlier research

- Herriman and Millcreek were "not found" in `local-records.md` 6. Millcreek has an iWorQ portal. Herriman has no portal but has a web form and monthly reports.
- Sandy was "not found". Sandy uses Cityworks.
- Taylorsville was "Civic Access (third-party guide)". The city home page links Tyler EnerGov. Civic Access is a later Tyler name for EnerGov self service, so both names can be true (estimate).
- Riverton was "PDF application, portal not found". The city page shows: no portal, e-mail only.
- West Valley City was "PLL Portal (third-party guide)". The city page links to `pllportal.wvc-ut.gov`.
- Kuna, Garden City and unincorporated Ada County were "not found". Section 4.2 gives their links.
- The Star page `staridaho.org/bp` now returns 404. The new page is `staridaho.org/1243/Building-Department`.

## 5. Hosts for the egress deny list

Design rule 7.3 puts each city permit portal host on the deny list. The app never opens a portal page. Shared vendor hosts serve many cities, so deny the vendor domain and each subdomain.

| Deny | Reason |
|---|---|
| `accela.com` | Salt Lake City (`aca-prod.accela.com`) |
| `iworq.net` | Millcreek, Cottonwood Heights, Holladay, Bluffdale, Lehi, Eagle, Star, Kuna |
| `cityworksonline.com` | MSD, South Salt Lake |
| `eprocess360.com` | Murray |
| `onlama.com` | Draper |
| `pllportal.wvc-ut.gov` | West Valley City |
| `permit.westjordan.utah.gov` | West Jordan |
| `azsandy.sandy.utah.gov` | Sandy |
| `cityview.southjordanutah.gov` | South Jordan |
| `portal.taylorsvilleut.gov` | Taylorsville |
| `midvaleforms.midvaleut.gov` | Midvale online form (now unavailable) |
| `permits.cityofboise.org`, `pdsonline.cityofboise.org` | Boise |
| `citizenportal.meridiancity.org`, `eplanreview.meridiancity.org` | Meridian |
| `apps.adacounty.id.gov` path `/cobra/` | Ada County. Deny the path only if another part of the app uses `apps.adacounty.id.gov`. |
| `webdme.slcgov.com` | Salt Lake City historic permit search |

Note: none of these hosts is a listing portal. The deny rule comes from the design, not from the home IP rule of CLAUDE.md section 3.

## 6. Possible machine sources (not in the current design)

The current design (area-intel 3 and AI-6) reads only the SLC and Boise ArcGIS layers. These issued-permit files could add data for some cities. Each needs an owner decision and a new work package.

| City | File | Range seen | Fields | Fit |
|---|---|---|---|---|
| Riverton | Monthly XLSX | 2022-01 to 2026-09 | Site address, description, date, status, valuation | Good. No parcel number. Join by address. |
| Garden City | Monthly XLSX | 2021 to 2026-10 | Not opened | Fields not known |
| Ada County (unincorporated) | XLS in half-month files | 2005 to 2024 | Not opened | Stale. No 2025 or 2026 file. |
| Boise | PDS Online report, Excel, for a date range | Not checked | Not opened | The report is a form post on a city portal host. |
| Herriman, Kuna, South Salt Lake, Cottonwood Heights, Salt Lake City | Monthly PDF | See section 4 | Not opened | PDF text parse. Fragile. |

All these files may hold contractor or owner names. A loader must store no person name (design 4.2, rule 4).

## 7. Limits

- `verified = true` means that an official page links to the URL on 2026-11-14. Nobody searched a real address in most portals.
- A portal URL can change without notice. Salt Lake City moved Accela to the cloud and says old links may not work. Star moved its site.
- Several "Public search" values are `unknown`. An account may be necessary to see a permit in Cityworks, eProcess360, Onlama and EnerGov portals (not checked).
- The software name of 5 rows comes from the URL or the host name, not from the city text.
- Midvale says its online form is unavailable on 2026-11-14. This can change.
- Some city sites refuse automatic readers. A later automatic link check can fail on these sites, although the page works in a browser.

## 8. Owner check (runbook)

Do these steps one time in a normal browser. The app does not do them.

1. Open `scout/data/permit_portals.csv`.
2. For each row with `public_search = unknown`, open `portal_url` and look for a search without login.
3. Type one known address in that city.
4. Write `yes` or `no` in `public_search`. Put the search page link in `search_url`.
5. If a link fails, find the new link on the `source_url` page. Update `portal_url` and `verified_on`.
6. Give the changed file to the lead agent.

## 9. Sources

Each row of the seed has its `source_url`. The main pages:

- Salt Lake City: https://www.slc.gov/buildingservices/how-to-research-building-permits-online/
- Greater Salt Lake MSD: https://msd.utah.gov/205/Building-Permits-Inspections
- Sandy: https://sandy.utah.gov/1676
- Taylorsville: https://www.taylorsvilleut.gov/
- Riverton reports: https://www.rivertonutah.gov/building/permits-report.php
- Lehi: https://www.lehi-ut.gov/departments/building-and-inspections/
- Boise: https://www.cityofboise.org/permitting-and-licensing-system-help/
- Meridian: https://meridiancity.org/community-development/building/applications/
- Ada County records: https://adacounty.id.gov/developmentservices/building-division/permit-records/
