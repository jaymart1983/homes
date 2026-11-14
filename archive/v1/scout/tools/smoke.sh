#!/bin/bash
# Scout API smoke test — run ON the unraid host (hits the backend on 127.0.0.1:8000).
# Asserts core endpoints 200 + data counts have not regressed below a baseline.
B="http://127.0.0.1:8000"
fail=0
chk() { # chk PATH  (must be 200)
  code=$(curl -s -o /tmp/smoke_r -w "%{http_code}" "$B$1")
  if [ "$code" != "200" ]; then echo "FAIL $1 -> $code"; fail=1; else echo "ok   $1"; fi
}
opt() { # opt PATH  (new endpoint; report only, never fail)
  code=$(curl -s -o /dev/null -w "%{http_code}" "$B$1"); echo "opt  $1 -> $code"
}
echo "--- core endpoints ---"
chk "/health"
chk "/listings/search?limit=5"
chk "/listings/search?south=43.5&west=-116.45&north=43.75&east=-116.05&limit=50"
chk "/listings/detail?id=$(docker exec scout-postgres-1 psql -U scout -d scout -tA -c "SELECT id FROM listings LIMIT 1" 2>/dev/null)"
chk "/campgrounds?limit=5"
chk "/events?limit=5"
chk "/dashboard/summary"
chk "/dashboard/trends?metric=new&days=30"
chk "/scrape/queue?limit=5"
echo "--- new endpoints (optional) ---"
opt "/locations"
opt "/weather?lat=43.6&lng=-116.2"
opt "/secrets"
opt "/features"
echo "--- data-count regression (vs baseline floor) ---"
LF=${L_FLOOR:-5000}; CF=${C_FLOOR:-3500}; EF=${E_FLOOR:-150}
c() { docker exec scout-postgres-1 psql -U scout -d scout -tA -c "SELECT count(*) FROM $1" 2>/dev/null; }
L=$(c listings); C=$(c campgrounds); E=$(c events)
echo "listings=$L (floor $LF)  campgrounds=$C (floor $CF)  events=$E (floor $EF)"
[ "${L:-0}" -lt "$LF" ] && { echo "FAIL listings regressed"; fail=1; }
[ "${C:-0}" -lt "$CF" ] && { echo "FAIL campgrounds regressed"; fail=1; }
[ "${E:-0}" -lt "$EF" ] && { echo "FAIL events regressed"; fail=1; }
echo "SMOKE $([ $fail = 0 ] && echo PASS || echo FAIL)"
exit $fail
