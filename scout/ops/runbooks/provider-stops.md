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
| 500, 502, 503, 504, timeout | Retry 3 times, after 10 s, 60 s and 300 s. A request that fails after its retries writes a `failure` event (`request_server`, `request_network` or `request_other`) and an alert at once. The run stops. |
| 5 failures in sequence, or more than 20 percent failures in a run of 10 requests or more | Pause the provider until 00:00 (America/Denver). Alert. |
| 3 pauses in 7 days | Disable the provider. Alert. |
| 200 with zero rows for a part that had rows | Counts as a failure. No listing changes. |
| Vendor balance falls more than 2 credits below the counter in one run | Stop: the provider is disabled. Alert. |

- A pause ends by itself. A stop or a disable stays until the owner enables the provider again.
  The pause count starts again after each stop or disable.
- How the failure rules count:
  - Sequence rule: each failed attempt (429, 5xx, timeout, network error) and each failure that the
    connector reports (zero rows, schema failure) adds 1 to `jobs.provider.failure_seq`. The count continues
    from run to run. A 2xx response, a pause and a stop set it to 0. Example: a run makes 4 attempts and
    stops (count 4). The first failed attempt of the next run is the fifth failure, so the provider pauses.
  - Share rule: only a request that ends with no 2xx response after its retries is a failure.
    A request that a retry recovers is not a failure. The rule counts the requests of one run.
- The pause is in Postgres (`jobs.provider.paused_until`). It survives a worker restart (check E-12).
- Each hour the worker reads the ledger (`jobs.request_log`) of the last 24 hours:
  - E-5: a row to a listing portal or a portal image host whose request left the worker
    disables all providers at once and writes the alert "A request to a listing portal left the worker".
    Exception: the Web Push provider (`web-push`, egress class `push`) stays enabled, so the push of this
    alert can leave. Its allowlist holds only the Web Push hosts. If the portal row is a row of the Web Push
    provider, the worker disables it too.
    A refused row (`denied`, `budget`, `paused`) writes a warning only.
  - E-6: a row whose host is not in the host list of its provider row writes the alert
    "A request went to a host outside the provider host lists".
- Each alert and warning goes to the in-app list and, as a Web Push, to each admin user.
  The E-5 alert also gets its push (see the exception above).
  The owner has not confirmed this exception yet. PLAN.md says "disable all providers".
  To disable the Web Push provider too after an E-5 alert, turn off its switch on the Jobs page.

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
   Check the RealtyAPI status page. A `failure` row with reason `request_server` or `request_network`
   shows a request that failed after its retries. Read the count of failures in sequence:
   `select key, failure_seq from jobs.provider`.
4. Fix the cause. Then enable the provider again (step 6).

## 6. Enable a provider again

Use the switch on the Jobs page (More > Jobs, runbook `jobs-page.md` section 4). Do not use SQL.

1. Open More > Jobs as an admin user.
2. Turn on the switch of the provider.
3. The switch clears the pause and the block count. It writes one row in `ops.audit_log`.
4. If the page shows a reason and the switch stays off, correct the setting first (`jobs-page.md` section 4.1).

The switch refuses settings that the budget module refuses, for example a RealtyAPI provider in billing
mode `free`. The worker refuses each request of such a provider too, also after an enable with SQL.

## 7. Alert E-5: a request to a listing portal left the worker

This alert means that the home IP may have sent a request to a listing portal. All providers are disabled,
except the Web Push provider (see the exception at the top of this runbook).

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
