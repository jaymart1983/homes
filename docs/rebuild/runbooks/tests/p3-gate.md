# P3-GATE: phase 3 gate (owner)

Rules: `docs/rebuild/PLAN.md` section 13.5 (row P3-GATE) and section 6.3 (E-13). Record file: `docs/rebuild/phase-3-report.md`.

## 1. Before you start

1. All phase 3 packages are done. The owner tests of phase 3 are recorded: PC-10 (`pc10-property-t1-t3.md`), T-A1, T-C1 and T-O1 (`ai12-area-intel.md`).
2. The first places load (Overture and OSM) ran.
3. Section 4 of `README.md` in this folder is done.

## 2. 24-hour capture after the first places load (E-13)

1. On the server, start the capture right after the first places load:

   ```
   /mnt/user/appdata/scout/ops/capture.sh start 86400
   ```

2. Use the app as usual for 24 hours. Request one area report during the capture.
3. After 24 hours, write the summary:

   ```
   /mnt/user/appdata/scout/ops/capture.sh summary
   ```

4. Copy the newest `summary.txt` to `~/scout-tests/p3/` on the Mac.
5. List the publisher RSS hosts and the UGRC and UGS hosts of the reference layers. They are in the provider rows of the Jobs page. Write one host on each line in `~/scout-tests/p3/extra-hosts.txt`.
6. Check the summary:

   ```
   cd <repository>/scout
   uv run --locked python ops/tests/owner/capture_check.py ~/scout-tests/p3/summary.txt --phase 3 \
     --hosts-file ~/scout-tests/p3/extra-hosts.txt --out ~/scout-tests/p3/e13.md
   ```

Expected result: PASS. Only the Tunnel, DNS, the phase 1 hosts, `api.anthropic.com` and the phase 3 hosts of PLAN.md section 6.1 occur.

- FAIL: a portal name left a bridge. Disable all providers at once. Tell the lead agent.
- CHECK: find the provider of the name. If it is a correct host, add it to its provider row and to `extra-hosts.txt`. Record the reason.

## 3. Requests each day and host check

On the server, run:

```
/mnt/user/appdata/scout/ops/dc.sh exec -T db psql -X -U scout -d scoutguide -v ON_ERROR_STOP=1 \
  -v days=7 < /mnt/user/appdata/scout/owner-tests/sql/p3-gate.sql
```

Expected result:

| Check | Pass condition |
|---|---|
| Most requests on one day, all providers | Fewer than 300 (estimate) |
| Sent hosts on no provider host list | 0 |
| Table of requests by day and provider | Each provider stays under its daily limit. Blocks are 0 or explained. |

If a day has 300 or more requests, find the provider with the most requests. A bulk import (B3 parcel points, Overture) can cause it. Record the reason. The gate passes only if the normal days stay under 300.

## 4. Record table

Copy into `docs/rebuild/phase-3-report.md`, with the kit tables below it:

| Check | Date | Result | Pass |
|---|---|---|---|
| E-13 capture after the first places load | | names and ports | yes / no |
| Most requests on one day | | _ | fewer than 300 |
| Hosts not on a provider list | | | 0 |
| PC-10 recorded | | | yes / no |
| T-A1 recorded | | | yes / no |
| T-C1 recorded and seeded | | | yes / no |
| T-O1 recorded | | | yes / no |
