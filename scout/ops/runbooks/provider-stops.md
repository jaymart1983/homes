# Runbook: provider stops, pauses and ledger alerts (work package L8)

The owner runs these steps on the Unraid host. An agent never runs them.
These steps send no request to RealtyAPI or to any other provider.

Background (`docs/rebuild/design/subsystem-listings.md` sections 8.1, 8.2 and 8.4, code
`scout/scout/ingest/errors.py` and `scout/scout/jobs/alerts.py`):

- The worker applies these rules to each response of RealtyAPI (`realtyapi-redfin`, `realtyapi-realtor`):

| Response | Action of the worker |
|---|---|
| 401, 403 | Stop: the provider is disabled. Alert. No retry. |
| 402 | Stop: the provider is disabled. Alert "no credits". No retry. |
| 400, 404 | No retry. The parameters go to `jobs.provider_event`. The run skips the part. The fifth such response stops the run. |
| 429 | Wait for `Retry-After` (300 s at most). Retry 2 times. Then pause the provider for 1 hour (or the longer `Retry-After`, 7 days at most). |
| 500, 502, 503, 504, timeout | Retry 3 times, after 10 s, 60 s and 300 s. |
| 5 failures in sequence, or more than 20 percent failures in a run of 10 requests or more | Pause the provider until 00:00 (America/Denver). Alert. |
| 3 pauses in 7 days | Disable the provider. Alert. |
| 200 with zero rows for a part that had rows | Counts as a failure. No listing changes. |
| Vendor balance falls more than 2 credits below the counter in one run | Stop: the provider is disabled. Alert. |

- A pause ends by itself. A stop or a disable stays until the owner enables the provider again.
  The pause count starts again after each stop or disable.
- The pause is in Postgres (`jobs.provider.paused_until`). It survives a worker restart (check E-12).
- Each hour the worker reads the ledger (`jobs.request_log`) of the last 24 hours:
  - E-5: a row to a listing portal or a portal image host whose request left the worker
    disables all providers at once and writes the alert "A request to a listing portal left the worker".
    A refused row (`denied`, `budget`, `paused`) writes a warning only.
  - E-6: a row whose host is not in the host list of its provider row writes the alert
    "A request went to a host outside the provider host lists".
- Each alert and warning goes to the in-app list and, as a Web Push, to each admin user.
  When all providers are disabled (E-5), the Web Push provider is disabled too. Then the alert is in the app only.

The examples use the superuser `scout`. Use the name in `SCOUT_DB_SUPERUSER` if it is different.

## 1. Read the provider state and the last events

```sh
cd /mnt/user/appdata/scout/ops
./dc.sh exec -T db psql -X -U scout -d scoutguide -c \
  "select key, enabled, paused_until, pause_reason from jobs.provider order by key"
./dc.sh exec -T db psql -X -U scout -d scoutguide -c \
  "select at, provider_key, run_id, kind, reason_code, status_code, paused_until, detail
     from jobs.provider_event order by id desc limit 20"
```

## 2. A stop with reason `auth` (HTTP 401 or 403)

1. Log in to the RealtyAPI dashboard on the Mac. Check that the plan is active and that the key is valid.
2. If the key changed, write the new key to the worker key file (`scout/ops/runbooks/worker.md`).
3. Enable the provider again (step 6).

## 3. A stop with reason `no_credits` (HTTP 402)

1. Check the balance on the RealtyAPI dashboard.
2. Buy credits, or wait for the plan renewal.
3. Enable the provider again (step 6).

## 4. A stop with reason `balance_mismatch`

The vendor balance fell more than the counter recorded. A request can cost more than 1 credit,
or a second user (for example a manual test with the same key) uses the key.

1. Compare the dashboard balance with the counter:

```sh
./dc.sh exec -T db psql -X -U scout -d scoutguide -c \
  "select day, requests, credits, credit_corrections, vendor_balance, vendor_balance_at
     from jobs.provider_usage where provider_key = 'realtyapi-redfin' order by day desc limit 7"
```

2. Find the other use of the key. Stop it, or make a new key for Scout.
3. Enable the provider again (step 6).

## 5. A disable after 3 pauses in 7 days, or a run stop after 5 bad requests

1. Read the events of step 1. A `bad_request` row holds the method, the path and the query parameters.
2. A pause with reason `rate_limit` means that RealtyAPI limits the rate. Keep the gap of 2 s or more
   (`jobs.provider.min_gap_ms`).
3. A pause with reason `failures_sequence` or `failures_share` means that RealtyAPI fails often.
   Check the RealtyAPI status page.
4. Fix the cause. Then enable the provider again (step 6).

## 6. Enable a provider again

The Jobs page (work package L12) will have a switch. Until then, use SQL:

```sh
./dc.sh exec -T db psql -X -U scout -d scoutguide -c \
  "update jobs.provider set enabled = true, paused_until = null, pause_reason = null,
          block_count = 0, updated_at = now()
    where key = 'realtyapi-redfin'"
```

## 7. Alert E-5: a request to a listing portal left the worker

This alert means that the home IP may have sent a request to a listing portal. All providers are disabled.

1. Do not enable a provider yet.
2. Read the ledger report. The command reads only. It changes no provider:

```sh
./dc.sh exec -T worker python -m scout.jobs.alerts ledger
```

3. The field `portal_left` names the host, the provider and the outcome of each such row.
4. Find the code path that sent the request. Check the deny list in `scout/scout/egress/deny.py`.
5. Run the packet capture of check E-13 (`capture.sh`) for 24 hours after the fix.
6. Enable the providers one at a time (step 6). The same old ledger row does not disable them again.
   A new portal row disables all providers again.

## 8. Alert E-6: a request went to a host outside the provider host lists

1. Run the ledger report of step 7. The field `unknown_hosts` names each host and its provider.
2. Compare it with `select key, hosts, path_prefixes from jobs.provider`.
3. If the host list changed after the request, no action is necessary.
   Else find the code path that sent the request. The egress client refuses each host outside the list,
   so such a row needs an investigation.
