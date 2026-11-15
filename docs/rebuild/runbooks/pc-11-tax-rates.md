# Runbook PC-11: yearly tax rates and the Lehi join check

Work package PC-11. Design: `docs/rebuild/design/subsystem-property-context.md` sections 5.2 to 5.4 and 9 (owner action 4).

The app shows "Estimated tax for you (estimate)" for each listing with a matched parcel.

- Salt Lake County: the county parcel layer gives the rate. No yearly file is necessary.
- Lehi (Utah County) and Ada County: the rate comes from `ref.tax_rate`. Load one file each year.
- Lehi also needs a passed test T3. Until then, the panel shows "rate not available" for Lehi.

The loader sends no network request. You download the state files yourself.

## 1. When to do this

- Do it one time each year, in January. The states publish the rates of the last tax year then.
- Do it again when the state publishes a corrected file.

## 2. Get the state files

1. Utah: open https://tax.utah.gov/propertytax/rates/area-rates/ and download the newest "Tax Rates by Area" file (PDF).
2. Idaho: get the levy rate of each tax code area (TCA) of Ada County for the same year.
   The Idaho State Tax Commission and the Ada County web site publish the levy rates. The research did not find one fixed address.
3. Write down the URL of each file. The loader stores it in `ref.tax_rate.source_url`.

## 3. Make one CSV file for each state

Copy the rows of the counties of the rebuild into a CSV file. Use UTF-8.

| Column | Content |
|---|---|
| `county` or `county_fips` | County name of the state (`Utah`, `Salt Lake`, `Ada`) or the 5-digit FIPS code (49049, 49035, 16001). |
| `district_code` | The tax area or TCA code. Copy it as the file gives it, for example `010`, `010 - LEHI CITY` or `01-6`. |
| `rate` | The total rate of the area. Use a fraction (0.009611) or a percent (0.9611). |
| `district_name` | Optional. The loader ignores it. |

Rules:

- Keep the header row.
- Rows of other counties of the same state are permitted. The loader skips them.
- A row with an empty rate is skipped.
- A line that starts with `#` is a comment.
- Do not put a comma inside a value. Put a value with a comma in double quotes.

Example (Utah, fraction):

```
county,district_code,district_name,rate
Utah,010,LEHI CITY,0.010120
Utah,011,LEHI CITY (SPECIAL AREA),0.010450
```

## 4. Check the file

Run this on a computer with the repository. The check opens no database connection.

```
cd scout
uv run python -m scout.records.tax_rates load /path/utah-2025.csv --state UT --year 2025 \
  --source-url https://files.tax.utah.gov/propertytax/tax-rates/area-rates/taxarearates2025.pdf --dry-run
```

- For a file with percent values, add `--rate-unit percent`.
- The command lists each error with its line number. Correct the file and run the check again.
- A rate of 0.1 or more is an error. Check the rate unit.
- A rate below 0.001 is an error. This occurs when a file with fraction values has `--rate-unit percent`. Check the rate unit.
- Two codes that give the same key with two different rates are an error. Tell the developer. The format map needs a change.

## 5. Load the file

Run the same command without `--dry-run` inside the worker container. The worker settings give the database connection.

Run the commands on the Unraid server in the folder of the compose files (`scout/ops`). `dc.sh` runs `docker compose` for the project `scoutv2`.

1. Copy the CSV file into the worker container:

```
./dc.sh cp /path/utah-2025.csv worker:/tmp/utah-2025.csv
```

2. Run:

```
./dc.sh exec worker python -m scout.records.tax_rates load /tmp/utah-2025.csv \
  --state UT --year 2025 --source-url <URL of the state file>
```

3. The loader replaces the rows of each county and year in the file. Other years stay.
4. Read the report at the end. It gives the parcel district codes that find a rate, for each county.
5. If many codes have no rate, send the report to the developer. Do not edit `ref.tax_rate` by hand.

To see the report again later:

```
./dc.sh exec worker python -m scout.records.tax_rates report --state ID --year 2026
```

## 6. Lehi join check (test T3)

Test T3 is in work package PC-10. Record the result in `docs/rebuild/research/tax-join-test.md`.

1. Take the `TAX_DISTRICT` of one Lehi parcel (for example `10`).
2. Find the same tax area in the Utah file (for example `010 - LEHI CITY`).
3. Load the Utah file (section 5). The report must show the Lehi code with a rate.
4. Compare the rate with the tax area rate on the Utah County property page of the same parcel.
5. If the rates agree, record a pass. Run this SQL as `scout_owner` or `scout_app` (the worker role cannot write settings):

```
INSERT INTO ops.setting (key, value, updated_by)
VALUES ('tax.join_check.49049',
        '{"status": "passed", "test": "T3", "checked_on": "YYYY-MM-DD", "note": "<short result>"}',
        'user:<your id>')
ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now(), updated_by = EXCLUDED.updated_by;
```

6. If the rates do not agree, record `"status": "failed"`. The panel continues to show "rate not available" for Lehi. Tell the developer.

A pass needs the `checked_on` date. A value with no date has no effect.

## 7. Idaho homeowner exemption

`scout/data/tax_rules_2026.yaml` holds the Idaho exemption: 50 % of the home value, up to one acre of land, maximum 125,000 USD.
PC-11 checked it on 2026-11-15 on the Idaho State Tax Commission page and in Idaho Code 63-602G.

For a new tax year:

1. Open https://tax.idaho.gov/taxes/property/homeowners/exemption/ and Idaho Code 63-602G.
2. If a value changed, tell the developer. The developer adds a new year file and runs the seed.
