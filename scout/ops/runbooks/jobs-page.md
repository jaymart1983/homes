# Runbook: Jobs page usage panel (work package L12)

The Jobs page is at `https://app.scoutguide.net/jobs` (More > Jobs).
It shows one panel for each provider row of `jobs.provider`. RealtyAPI providers come first.
The page sends no request to a data source. It reads the counters of the database.

Background: `docs/rebuild/design/subsystem-listings.md` sections 5.5, 8.4, 10.1 and 11 (row L12),
`docs/rebuild/PLAN.md` section 5. Code: `scout/scout/api/jobs.py`, `scout/scout/jobs/usage.py`,
`scout/scout/jobs/key_state.py`, `scout/web/src/lib/jobs/UsagePanel.svelte`.

The examples use the superuser `scout`. Use the name in `SCOUT_DB_SUPERUSER` if it is different.
The owner runs each command on the Unraid host. An agent never runs them.

## 1. What the panel shows

| Value | Source |
|---|---|
| Credits today | `jobs.provider_usage` for today (America/Denver). Also the requests and the refused reservations. |
| Credits this month | The sum of the month. The monthly credit cap of the budget module is under it. |
| Forecast for the month end | Rule of section 2. |
| Cost in USD | The month spend formula of design 5.5 for this month, and for the forecast. |
| Vendor balance | The last `x-credits-remaining` value, its time, and the days of use that it covers (mean of the last 7 full days). |
| Key presence | The state of the key file and its last 4 characters (section 3). |
| Last stops and pauses | The last 5 rows of `jobs.provider_event` in 30 days. The page does not show the detail column. |

A provider in billing mode `free` with no RealtyAPI key shows the request counts only.

## 2. Forecast rule (floodInfo included)

1. Listing part: (credits this month - floodInfo credits this month) x days of the month / day of the month.
2. floodInfo part (provider `realtyapi-redfin` only): 200 credits, or the real floodInfo use of the month when
   it is higher. 200 is the monthly cap of the daily floodInfo batch (property context design 6.3).
   Each floodInfo call costs 1 credit.
3. Forecast = listing part + floodInfo part.
4. The floodInfo use of the month is the sum of `jobs.run.requests_made` of the runs of the source
   `realtyapi-floodinfo`. Work package PC-7 must use this source slug.
5. The plan estimate under the forecast is 2,190 to 3,080 credits each month (PLAN.md section 5, estimate).
   This range includes 0 to 200 floodInfo credits.
6. "Buy about N credits" shows in billing mode `credits` only. N = the forecast, cut to the monthly credit
   cap, minus the credits already used this month, minus the vendor balance. The budget refuses each credit
   above the cap, so the page never tells you to buy more than the cap. Use this value for the monthly
   credit purchase (owner action O4). In billing mode `pro` the plan includes the credits, so the page
   shows no purchase advice.

## 3. Key presence

The key is a file secret of the `worker` container only (design 10.1). The `app` container has no key.
The worker reads the key file at start and then each hour. It writes the state and the last 4
characters to `jobs.provider` (`key_state`, `key_last4`, `key_checked_at`). The column never holds more.

| Page text | Meaning | Action |
|---|---|---|
| Key present, ends in XXXX | The worker read a valid key. | Compare the 4 characters with the RealtyAPI dashboard. |
| Key missing | The worker found no key file. | Copy the key file to the server (design 10.1, steps 2 to 5). Restart the worker. |
| Key not valid | The key file exists, but its value is empty or has a space. | Write the key again with no space and no extra line. Restart the worker. |
| Key state not reported | The worker did not report in the last 3 hours. | Check the worker (`scout/ops/runbooks/worker.md`). |

Restart the worker:

```sh
cd /mnt/user/appdata/scout/ops
./dc.sh restart worker
./dc.sh exec -T db psql -X -U scout -d scoutguide -c \
  "select key, key_state, key_last4, key_checked_at from jobs.provider where key like 'realtyapi-%'"
```

## 4. Enable switch

- Only an admin can use the switch. A member sees the switch, but cannot use it.
- On: the provider can send requests again. The switch also clears the pause and the block count
  (the same as step 6 of `provider-stops.md`).
- Off: the provider sends no new request. The reason "Turned off on the Jobs page" goes to `pause_reason`.
- Each change writes one row in `ops.audit_log` (table `jobs.provider`, field `enabled`).
- The switch refuses "On" in these conditions. The page shows the reason:
  1. The budget module refuses the settings, for example a price below the floor.
  2. A RealtyAPI provider (`realtyapi-*`) has billing mode `free`. That mode has no monthly credit cap.
     The worker uses the same rule. It refuses each request of such a provider, also when the provider
     was enabled with SQL.
  3. A RealtyAPI provider has no daily credit limit (`daily_credit_limit` is NULL).
- Use this switch to enable a provider. Do not enable a provider with SQL.
- The global pause (`egress.global_pause`) stops all providers. The page shows it, but it has no switch for it.
  Use `scout/ops/runbooks/worker.md` to turn it off before the first live run.

### 4.1 Set the billing mode before you enable RealtyAPI

Use the prices that you recorded at test T1 (owner action O1). Do not use a price that you did not measure.
Replace each `<...>` value.

The commands also set the limits of design section 5.5:

| Column | Value | Effect |
|---|---|---|
| `daily_credit_limit` | 300 | Daily limit in the steady state. |
| `first_load_daily_credit_limit` | 1500 | Daily limit while `budget_phase` is `first_load`. |
| `budget_phase` | `first_load` | Set `steady` after the first load (see below). |
| `alert_target_credits` | 4000 | Usage alerts at 50, 80 and 95 percent of this value. |

The switch refuses a RealtyAPI provider with no `daily_credit_limit`.

Credits mode (prepaid credits):

```sh
./dc.sh exec -T db psql -X -U scout -d scoutguide -c \
  "update jobs.provider set billing_mode = 'credits', credit_price_usd = <price of one credit>,
          daily_credit_limit = 300, first_load_daily_credit_limit = 1500, budget_phase = 'first_load',
          alert_target_credits = 4000, updated_at = now() where key = 'realtyapi-redfin'"
```

PRO mode (a plan with included credits):

```sh
./dc.sh exec -T db psql -X -U scout -d scoutguide -c \
  "update jobs.provider set billing_mode = 'pro', plan_fee_usd = <fee>, plan_included = <credits>,
          overage_price_usd = <price above the plan>,
          daily_credit_limit = 300, first_load_daily_credit_limit = 1500, budget_phase = 'first_load',
          alert_target_credits = 4000, updated_at = now() where key = 'realtyapi-redfin'"
```

The code refuses a credit price below 0.005 USD, an overage price below 0.004 USD and more than
20,000 included credits. The 50 USD month ceiling in code always applies.

When the first load ends (design section 5.4), set the steady state:

```sh
./dc.sh exec -T db psql -X -U scout -d scoutguide -c \
  "update jobs.provider set budget_phase = 'steady', updated_at = now() where key = 'realtyapi-redfin'"
```

Then turn the provider on with the switch on the Jobs page (section 4).

## 5. Check

1. Open More > Jobs on the phone. The panel of `realtyapi-redfin` is first.
2. The key text shows the last 4 characters of the key in the RealtyAPI dashboard.
3. Turn the switch on and off one time. Then read the audit rows:

```sh
./dc.sh exec -T db psql -X -U scout -d scoutguide -c \
  "select at, actor, old_value, new_value from ops.audit_log
    where table_name = 'jobs.provider' order by id desc limit 5"
```
