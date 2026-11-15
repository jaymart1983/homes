# P1-GATE: phase 1 gate (owner)

Rules: `docs/rebuild/PLAN.md` section 13.3 (row P1-GATE) and section 6.3 (E-1 to E-13). Record file: `docs/rebuild/phase-1-report.md`.

## 1. Before you start

1. L14 (first live run), UI-01 and MOB-01 are done.
2. The first refresh ran. Owner action O7 (the 24-hour capture after the first refresh) can start now.
3. Section 4 of `README.md` in this folder is done.

## 2. E-1 to E-12 (lead agent, CI)

The lead agent runs these checks and gives you the result. Each check must pass on the commit that is deployed.

| Check | How | Pass condition |
|---|---|---|
| E-1 egress unit test | `scout/ops/ci/python.sh` and `scout/ops/ci/egress.sh` | Each denied domain fails before DNS and writes a `denied` row |
| E-2 import check | `scout/ops/ci/python.sh` | Only `scout.egress` imports an HTTP client |
| E-3 image check | `scout/ops/ci/no-browser.sh source` and `image` | No browser in an image |
| E-4 portal names | `deploy.sh` output, and `scout/ops/ci/ops.sh` | Each portal name resolves to `0.0.0.0` in `app` and `worker` |
| E-5 daily ledger query | Section 3 of this runbook, and the L8 tests | 0 `sent` rows to a portal host |
| E-6 host check | Section 3 of this runbook, and the L8 tests | Each host is on a provider host list |
| E-7 CSP | `scout/ops/ci/app-db-tests.sh` and `scout/ops/ci/web.sh` | The exact policy, the map loads |
| E-8 output filter | `scout/ops/ci/app-db-tests.sh` | No portal image URL in any output |
| E-9 explorer render | `scout/ops/ci/web.sh` | Portal URLs as plain text only |
| E-10 global pause | `scout/ops/ci/worker.sh` | 0 new ledger rows with the pause on |
| E-11 budget | `scout/ops/ci/egress.sh` | A cap of 5 credits stops request 6 |
| E-12 block | `scout/ops/ci/worker.sh` | A 429 pauses the provider. The pause survives a restart. |

## 3. Database checks (E-5, E-6, money)

On the server, run:

```
/mnt/user/appdata/scout/ops/dc.sh exec -T db psql -X -U scout -d scoutguide -v ON_ERROR_STOP=1 \
  < /mnt/user/appdata/scout/owner-tests/sql/p1-gate.sql
```

Expected result:

| Check | Pass condition | If it fails |
|---|---|---|
| E-5 portal rows that were not denied | 0 | Disable all providers in the Jobs page at once. Tell the lead agent. |
| Portal requests refused by the deny list | Information only | A high count means that some code tries a portal. Tell the lead agent. |
| E-6 sent hosts on no provider host list | 0 | Tell the lead agent. The value lists the hosts. |
| Linear month projection | 50 USD or less | Lower the detail limits. Do not buy more credits. |
| Newest vendor balance | Compare with the dashboard | See step 1 below. |

1. Open the RealtyAPI dashboard. Read the credit balance.
2. Compare it with "Newest vendor balance" of the SQL output. Use the newest value only.
3. Pass: the two values differ by 2 credits or fewer.
4. If they differ by 3 or more, the L8 rule stops the provider. Tell the lead agent.

Also open the Jobs page in the app. Read the projection for the month. Pass: 50 USD or less.

## 4. 24-hour capture after the first refresh (O7, E-13)

1. On the server, start the capture after the first refresh:

   ```
   /mnt/user/appdata/scout/ops/capture.sh start 86400
   ```

2. After 24 hours, write the summary:

   ```
   /mnt/user/appdata/scout/ops/capture.sh summary
   ```

   The script returns 1 when a port other than 7844 and 53 occurs. In phase 1 port 443 is expected. Continue with step 3.
3. Copy the newest `summary.txt` to `~/scout-tests/p1/` on the Mac. Check it:

   ```
   cd <repository>/scout
   uv run --locked python ops/tests/owner/capture_check.py ~/scout-tests/p1/summary.txt --phase 1 \
     --out ~/scout-tests/p1/e13.md
   ```

Expected result: PASS. Allowed names: the Tunnel, `redfin.realtyapi.io`, `img.scoutguide.net` and the Web Push hosts. Allowed ports: 7844, 53 and 443.

- FAIL: a portal name left a bridge. Disable all providers at once. Tell the lead agent.
- CHECK: find the container that sent the name. Record the reason.

## 5. Record table

Copy into `docs/rebuild/phase-1-report.md`, with the kit tables below it:

| Check | Date | Result | Pass |
|---|---|---|---|
| E-1 to E-4, E-7 to E-12 (CI) | | commit _ | yes / no |
| E-5 portal rows not denied | | | 0 |
| E-6 hosts not on a list | | | 0 |
| E-13 capture after the first refresh | | | yes / no |
| Jobs page projection | | _ USD | 50 USD or less |
| SQL month projection | | _ USD | 50 USD or less |
| Dashboard balance and counter | | dashboard _, counter _ | difference 2 or less |
