# L0a: RealtyAPI tests T1 to T5 (owner)

Rules: `docs/rebuild/design/subsystem-listings.md` section 5.6. Kit script: `scout/ops/tests/owner/realtyapi_eval.py`.

## 1. Summary

| Test | Who | Credits | What it decides |
|---|---|---|---|
| T1 | Owner, on the RealtyAPI dashboard | 0 | Vendor-side stop, billing method |
| T2 | Owner (or the lead agent with your yes) | 0 or 1 | Does a failed request cost a credit? |
| T3 | Same | 0 or 1 | Does an empty result cost a credit? |
| T4 | Same | 2 | `bypolygon` tiles or `bylocation` parts |
| T5 | Same | 1 | Weekly Ada County sold search, or "no sold prices" |

- Limit: 10 credits or fewer for all of L0a and L0b. T6 (L0b) uses 0 RealtyAPI credits.
- Each request goes to `redfin.realtyapi.io` only. No request goes to a listing portal.
- Current state (owner decisions of 2026-11-14): a paid plan with 20,000 credits each month is active. The first pull is done. T1 still records the billing switches. T2 to T5 are still open.

## 2. Before you start

1. Make the work folder: `mkdir -p ~/scout-tests/l0a && cd ~/scout-tests/l0a`
2. The key is in the file `realtyapi` in the repository root. Only you read it. Do not paste it anywhere.
3. Read the dashboard credit balance. Write it down as `START`.

## 3. T1: dashboard (0 credits)

1. Open the RealtyAPI dashboard in the browser.
2. Record the credit price list and the minimum purchase.
3. Record the order of use for plan credits and bought credits.
4. Record each spend alert.
5. Find the answer to each question:
   - (a) Does overage apply to a credit balance?
   - (b) Is there an automatic top-up or recharge?
   - (c) Does Paddle keep a stored card that can pay again without a new action?
6. Turn off each item of (a), (b) and (c) that you can turn off.
7. Run the T1 rules. Use `off`, `on` or `cannot` for each switch. Use `removable` for the card if Paddle lets you remove it after each purchase.

   ```
   cd <repository>/scout
   uv run --locked python ops/tests/owner/realtyapi_eval.py t1 \
     --overage off --topup off --stored-card removable \
     --credit-price 0.005 --min-purchase 25 --out ~/scout-tests/l0a/t1.md
   ```

Expected result: a table with "Vendor-side stop" and "Billing method". Exit code 0 or 3.

## 4. Prepare T2 to T5 (0 credits)

1. Read the API description. It costs no credit and needs no key:

   ```
   curl -sS -o ~/scout-tests/l0a/openapi.json https://redfin.realtyapi.io/openapi.json
   ```

2. In `openapi.json`, find the path `/search/bypolygon`. Write down:
   - the name of the polygon parameter (`POLY_PARAM` below)
   - the coordinate order (longitude first or latitude first)
   - the separator format of the points
3. Find the name of the minimum price parameter of `/search/bylocation` (`MIN_PRICE_PARAM` below).
4. Write the Lehi polygon and the Salt Lake County tile. Use `--order latlon` if the API wants latitude first.

   ```
   cd <repository>/scout
   uv run --locked python ops/tests/owner/realtyapi_eval.py polygon --area ut-lehi --order lonlat \
     --out ~/scout-tests/l0a/lehi-polygon.json --text-out ~/scout-tests/l0a/lehi-polygon.txt
   uv run --locked python ops/tests/owner/realtyapi_eval.py polygon --tile ut-salt-lake-county-t01 --order lonlat \
     --out ~/scout-tests/l0a/slco-tile.json --text-out ~/scout-tests/l0a/slco-tile.txt
   ```

5. The text file has the format `x y,x y,...`. If `openapi.json` gives a different point format, change the text file to that format. Do not change the JSON file. The evaluation reads the JSON file.
6. Define the header helper in the terminal. It reads the key file and does not show the key:

   ```
   cd ~/scout-tests/l0a
   KEYFILE=<repository>/realtyapi
   rq() { curl -sS -G -H @<(printf 'x-realtyapi-key: %s\n' "$(cat "$KEYFILE")") "$@"; }
   ```

## 5. T2 to T5 (5 credits or fewer)

Send the requests in this order. The order is necessary for the credit count.

1. T5, Ada County sold search (1 credit):

   ```
   rq -D t5.headers -o t5.json "https://redfin.realtyapi.io/search/bylocation" \
     --data-urlencode "locationName=Ada County, ID" --data-urlencode "searchType=Sold" \
     --data-urlencode "soldWithin=Last_1_Month" --data-urlencode "resultCount=50"
   ```

2. T2, a wrong parameter (0 or 1 credit):

   ```
   rq -D t2.headers -o t2.json "https://redfin.realtyapi.io/search/bylocation" \
     --data-urlencode "locationName=Lehi, UT" --data-urlencode "resultCount=0"
   ```

3. T3, a search with zero results (0 or 1 credit). Use the parameter name from step 4.3:

   ```
   rq -D t3.headers -o t3.json "https://redfin.realtyapi.io/search/bylocation" \
     --data-urlencode "locationName=84006" --data-urlencode "MIN_PRICE_PARAM=50000000" \
     --data-urlencode "status=Active_ComingSoon_UnderContract" --data-urlencode "resultCount=10"
   ```

4. T4, the Lehi polygon (1 credit):

   ```
   rq -D t4-lehi.headers -o t4-lehi.json "https://redfin.realtyapi.io/search/bypolygon" \
     --data-urlencode "POLY_PARAM@lehi-polygon.txt" \
     --data-urlencode "status=Active_ComingSoon_UnderContract" --data-urlencode "resultCount=1000"
   ```

5. T4, one Salt Lake County tile (1 credit):

   ```
   rq -D t4-slco.headers -o t4-slco.json "https://redfin.realtyapi.io/search/bypolygon" \
     --data-urlencode "POLY_PARAM@slco-tile.txt" \
     --data-urlencode "status=Active_ComingSoon_UnderContract" --data-urlencode "resultCount=1000"
   ```

6. If a request gives HTTP 401, 402 or 429, stop. Do not repeat the request. Record the status.
7. If T2 gives HTTP 200, the API accepted `resultCount=0`. Record it. Do not try a second bad value without your yes.

## 6. Evaluate

```
cd <repository>/scout
uv run --locked python ops/tests/owner/realtyapi_eval.py probe ~/scout-tests/l0a \
  --start-balance <START> --slco-tile ut-salt-lake-county-t01 --out ~/scout-tests/l0a/probe.md
```

Expected result:

- Each row has a verdict. The script prints counts only.
- "T4 decision" says `bypolygon` or `bylocation`.
- "Credits for L0a and L0b" is 10 or fewer.

If "T4 Lehi rows outside the polygon" is CHECK, a few rows are within 100 m of the edge. Decide if the API uses the polygon. Write the reason in the record.

## 7. After the test

1. If T4 selects `bylocation`, do section 3 of `scout/ops/runbooks/search-parts.md`.
2. If T5 selects the sold search, tell the lead agent. Work package L9b adds `listings.sold_ada`.
3. If T2 or T3 cost a credit, tell the lead agent. The forecast gets 5 % more.
4. Remove `~/scout-tests/l0a/*.json` after you write the record. The files contain listing data.

## 8. Record table

Copy this table into `docs/rebuild/research/realtyapi-test.md`, new section "13. Tests T1 to T6 (L0a, L0b)". Paste the kit tables below it.

| Test | Date | Credits | Result | Decision |
|---|---|---|---|---|
| T1 (a) overage | | 0 | on / off / cannot | |
| T1 (b) top-up | | 0 | on / off / cannot | |
| T1 (c) stored card | | 0 | on / off / removable | |
| T1 price list, minimum purchase | | 0 | | Billing method: |
| T2 wrong parameter | | | HTTP status: | Failed request costs a credit: yes / no |
| T3 empty result | | | Rows: | Empty result costs a credit: yes / no |
| T4 Lehi polygon | | | Rows, rows outside: | |
| T4 SLCo tile | | | Rows, nextPage: | Search parts: bypolygon / bylocation |
| T5 Ada sold | | | Rows with a price: | Sold search: yes / no |
| Total L0a and L0b | | of 10 | | |
