# PC-10: property tests T1, T2 and T3 (owner)

Rules: `docs/rebuild/design/subsystem-property-context.md` sections 4.4 (T2) and 5.3 (T1, T3). Kit script: `scout/ops/tests/owner/property_eval.py`.

## 1. Summary

| Test | What it decides | Cost | Time |
|---|---|---|---|
| T1 | APN query or point query for Lehi and Ada County | 0 credits (the stored detail files have the APN) | 15 minutes |
| T2 (optional) | Shovels permits for each area: pass, fail or not tested | 0 USD, Shovels free plan, 400 credits or fewer | 30 minutes |
| T3 | Lehi tax-district code joins the Utah rate file, or "rate not available" | 0 | 15 minutes |

- Owner action 3.1 (approve 2 RealtyAPI detail credits) is not necessary. The first pull of 2026-11-14 stored the detail data of Lehi and Ada County.
- T1 and T3 send requests to free county GIS hosts only (`services1.arcgis.com`, `services2.arcgis.com`). They are not listing portals.
- Do not request an owner name or an owner address. The query URLs of the kit ask only for the parcel ID and the tax fields.

## 2. T1: APN format (0 credits)

1. Write the test rows. The script reads the stored files only:

   ```
   mkdir -p ~/scout-tests/pc10
   cd <repository>/scout
   for c in lehi ada; do
     uv run --locked python ops/tests/owner/property_eval.py apn-points \
       <repository>/.realtyapi-samples/live-2026-11-14 --county "$c" --count 3 --csv-out ~/scout-tests/pc10/t1-pairs.csv
   done
   ```

2. Make sure that `t1-pairs.csv` has 6 rows and a header.
3. Get the parcel at each point. The loop waits 2 seconds between requests (design gap):

   ```
   cd ~/scout-tests/pc10
   tail -n +2 t1-pairs.csv | while IFS=, read -r county pid apn lon lat url file; do
     curl -sS -o "$file" "$url"
     sleep 2
   done
   ```

4. Compare the keys:

   ```
   cd <repository>/scout
   uv run --locked python ops/tests/owner/property_eval.py apn-compare ~/scout-tests/pc10/t1-pairs.csv \
     --out ~/scout-tests/pc10/t1.md
   ```

Expected result:

| Row | Decision |
|---|---|
| "Decision lehi" and "Decision ada" with all keys equal | Use the APN query for that county. |
| Keys differ | Write a format map in PC-2, or use the point query only. The row shows if the keys differ only by leading zeros. |
| A row "no parcel at the point" | Use the next listing. Run `apn-points` with `--count 4`. |
| A row "error object" | The layer refused the query. Wait 1 hour. Repeat step 3 once. |

## 3. T2: Shovels free plan (optional)

You create the Shovels account. Claude does not create it. Never buy a paid Shovels plan (599 USD each month).

1. Create a free Shovels account. Store the key like the RealtyAPI key. Do not paste it in a chat.
2. On the account page, read the credit rule. Record it in the record table.
3. In the Scout app, select 5 listings in each area (Salt Lake County, Lehi, Ada County) that probably have a permit in the last year. Each listing must meet one of these conditions:
   - year built 2026
   - status "under construction" or "to be built"
   - an address from the SLC or Boise permit layer with an issue date after 2025-11-14.
4. Select 5 more listings in each area at random.
5. Make the record file `~/scout-tests/pc10/shovels.csv` with this header:

   ```
   area,group,permit_found,issue_date,description,credits
   ```

   - `area`: `slco`, `lehi` or `ada`.
   - `group`: `new` (step 3) or `random` (step 4).
   - `permit_found`, `issue_date`, `description`: `yes` or `no`.
   - `credits`: the credits that the query used.
   - Do not write the address in this file.
6. Query Shovels for the first address only. Record the credits of this query (lookup and results).
7. Check the projection. If the script says "Stop", stop the test. Record "not tested".

   ```
   uv run --locked python ops/tests/owner/property_eval.py shovels ~/scout-tests/pc10/shovels.csv --first-query-credits <n>
   ```

8. Query the other 29 addresses. Write one row for each query.
9. Run the step 7 command again with `--out ~/scout-tests/pc10/t2.md`.

Expected result for each area:

| Result | Decision |
|---|---|
| pass (4 or more of 5 new houses with a permit, an issue date and a description) | Enable the Shovels connector for that area only. |
| fail | The area keeps portal links only. No new test for 6 months. |
| not tested (fewer than 5 new houses) | Record "not tested". Not "fail". |

## 4. T3: Lehi tax district (0 credits)

1. Find the `TAX_DISTRICT` value of one Lehi parcel. It is in one of the `t1-lehi-*.json` files of T1 (`"TAX_DISTRICT"`).
2. Download the Utah tax-area rate file for the current year from `https://tax.utah.gov/propertytax/rates`.
3. Save the Utah County rows as CSV in `~/scout-tests/pc10/ut-rates.csv`. Keep the code column and the rate column. Write down the two column names.
4. Run the check:

   ```
   uv run --locked python ops/tests/owner/property_eval.py tax-district --code "<TAX_DISTRICT>" \
     --rates ~/scout-tests/pc10/ut-rates.csv --code-column "<code column>" --rate-column "<rate column>" \
     --out ~/scout-tests/pc10/t3.md
   ```

Expected result:

| Result | Decision |
|---|---|
| Codes match | Use them directly in PC-11. |
| Codes match after normalization | Write the format map in PC-11. |
| Not found | Write a format map in PC-11, or show "rate not available" for Lehi. |

## 5. Record tables

Copy into `docs/rebuild/research/tax-join-test.md`:

| Test | Date | County | Listings compared | Keys equal | Decision |
|---|---|---|---|---|---|
| T1 | | Lehi (LIR `PARCEL_ID`) | | | APN query / format map / point only |
| T1 | | Ada (`PARCEL`) | | | APN query / format map / point only |
| T3 | | Lehi `TAX_DISTRICT` | 1 | match / normalized / not found | |
| T3 rate file | | Year: | Source URL: | | |

Copy into `docs/rebuild/research/shovels-test.md`:

| Item | Date | Value | Decision |
|---|---|---|---|
| Credit rule on the account page | | | |
| Credits of the first query | | | Projection x 30: |
| Salt Lake County | | _ of 5 new, hit rate _ of 5 | pass / fail / not tested |
| Lehi | | _ of 5 new, hit rate _ of 5 | pass / fail / not tested |
| Ada County | | _ of 5 new, hit rate _ of 5 | pass / fail / not tested |
| Credits used | | _ of 400 | |
| Shovels API host (for the allowlist) | | | |
