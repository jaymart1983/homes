# Runbook: listing jobs (work package L9b)

The owner runs these steps on the Unraid host. An agent never runs them.
Step 1 and step 5 send no request. Step 3 starts the jobs. The jobs send requests to RealtyAPI and use credits.

Background (`docs/rebuild/design/subsystem-listings.md` sections 5.2, 5.5 and 6.3, code
`scout/scout/jobs/listings.py` and `scout/scout/jobs/run_budget.py`, migration
`scout/db/migrations/0170_l9b_listing_jobs.sql`):

| Job (`jobs.schedule.kind`) | Connector | When | Credits |
|---|---|---|---|
| `listings.refresh` | `realtyapi-redfin` (search) | Each day at 04:30 America/Denver | About 15 each day (estimate) |
| `listings.details` | `realtyapi-redfin-detail` (rule A) | Each hour, and after each refresh with new listings | 1 for each new listing, inside the daily limit |
| `listings.openapi_watch` | `realtyapi-openapi-watch` | Each week | 0 (the file needs no key and no credit) |

- Each row is off after install (`enabled = false`, `next_due_at` null).
- `listings.refresh` and `listings.details` use the paid provider `realtyapi-redfin`.
- `listings.openapi_watch` uses the free provider `openapi-realtyapi`. This provider can only get
  `https://redfin.realtyapi.io/openapi.json` (host and path allowlist). It has billing mode `free`.
  It is off after install.
  An error of the OpenAPI request pauses only `openapi-realtyapi`. The refresh and the detail job do not stop.
  Its requests count in its own `jobs.provider_usage` rows, not in the counter of `realtyapi-redfin`.
- A disabled or paused provider starts no job of that provider.
  The global pause (`egress.global_pause`) starts no job.
- `listings.sold_ada` does not exist. Test T5 (design section 5.6) decides if it exists. T5 has no result yet.
- Each run gets the budget of `scout.egress.budget`: the monthly cap, the 50 USD code ceiling and the daily
  limit. A search run also stops after "number of parts x 1.5, plus 2" credits (outcome `error`).
- After each refresh, the worker queues the new listings for details and starts the detail job within a minute.
  The refresh also sets its next time to 04:30 Denver time. A daylight saving change does not move it.
- The OpenAPI watch keeps the file in `raw.record` (source `realtyapi-openapi`). A changed file writes the alert
  "The RealtyAPI OpenAPI file changed" (step 5).

The examples use the superuser `scout`. Use the name in `SCOUT_DB_SUPERUSER` if it is different.

## 1. Read the state of the jobs

```sh
cd /mnt/user/appdata/scout/ops
./dc.sh exec -T db psql -X -U scout -d scoutguide -c \
  "select id, kind, enabled, run_interval, params, next_due_at, last_run_at from jobs.schedule
    where kind like 'listings.%' order by kind"
./dc.sh exec -T db psql -X -U scout -d scoutguide -c \
  "select key, enabled, paused_until, billing_mode, monthly_cap_usd from jobs.provider
    where key in ('realtyapi-redfin', 'openapi-realtyapi') order by key"
```

The first query must show 3 rows. The second query must show 2 rows. If a row is missing, the migration did not run.
Run `deploy.sh` again.

## 2. Preconditions

Do all of these steps before step 3:

1. The worker runs (`scout/ops/runbooks/worker.md`) and the key file exists. The Jobs page shows the key state
   `present`.
2. The billing settings of `realtyapi-redfin` are set (`scout/ops/runbooks/jobs-page.md`, section 4.1).
3. The search parts are loaded and enabled (`scout/ops/runbooks/search-parts.md`).
4. The newest `ops.backup_log` row is less than 24 hours old (PLAN.md section 13.3, row L14).
5. The global pause is off, and the provider `realtyapi-redfin` is enabled on the Jobs page.

## 3. Turn on the jobs

Do these steps in this order:

1. Turn on the free provider `openapi-realtyapi`. The Jobs page can do this, or use this command.
   The command does not change `realtyapi-redfin`.
2. Turn on the schedule rows. The refresh row gets its first time at the next 04:30 in Denver.
   A row with no `next_due_at` starts at the next scheduler tick (within one minute).

```sh
cd /mnt/user/appdata/scout/ops
./dc.sh exec -T db psql -X -U scout -d scoutguide -c \
  "update jobs.provider set enabled = true, paused_until = null, pause_reason = null, block_count = 0,
          updated_at = now()
    where key = 'openapi-realtyapi'"
./dc.sh exec -T db psql -X -U scout -d scoutguide -c \
  "update jobs.schedule set enabled = true, updated_at = now(),
          next_due_at = (date_trunc('day', now() at time zone 'America/Denver')
                         + interval '1 day 4 hours 30 minutes') at time zone 'America/Denver'
    where kind = 'listings.refresh' and area_id is null"
./dc.sh exec -T db psql -X -U scout -d scoutguide -c \
  "update jobs.schedule set enabled = true, updated_at = now()
    where kind in ('listings.details', 'listings.openapi_watch') and area_id is null"
```

To start the first refresh at once (for example for the first live run, row L14), set `next_due_at` to `now()`
for `listings.refresh`. After that run, the worker sets the next time to 04:30 again.

Check after 2 minutes: step 1 shows `last_run_at` for `listings.openapi_watch`, and `jobs.run` has a row with
outcome `ok` for the source `realtyapi-openapi`:

```sh
./dc.sh exec -T db psql -X -U scout -d scoutguide -c \
  "select r.id, s.slug, r.kind, r.started_at, r.outcome, r.requests_made, r.error
     from jobs.run r join core.source s on s.id = r.source_id order by r.id desc limit 10"
```

## 4. Turn off the jobs

To stop all listing requests at once, disable the providers `realtyapi-redfin` and `openapi-realtyapi` on the
Jobs page, or turn on the global pause. A disabled `realtyapi-redfin` does not stop the OpenAPI watch.
To turn off one job:

```sh
./dc.sh exec -T db psql -X -U scout -d scoutguide -c \
  "update jobs.schedule set enabled = false, updated_at = now() where kind = 'listings.details'"
```

A job that is in the queue already still starts. It then finds the provider state and sends no request
when the provider is disabled or paused.

If the Jobs page shows `openapi-realtyapi` as paused or disabled (for example after HTTP 403 or 429 on the OpenAPI
file), the paid jobs still run. Find the cause later. Then turn the provider on again with step 3, item 1.

## 5. The alert "The RealtyAPI OpenAPI file changed"

1. Compare the two newest files. The query shows the paths of each version:

   ```sh
   ./dc.sh exec -T db psql -X -U scout -d scoutguide -c \
     "select r.id, r.first_seen_at, r.is_current, jsonb_object_keys(r.payload->'paths') as path
        from raw.record r join core.source s on s.id = r.source_id
       where s.slug = 'realtyapi-openapi' order by r.id desc, path"
   ```

2. If a path or a parameter of `/search/bypolygon`, `/search/bylocation` or `/detailsbyid` changed, turn off
   `listings.refresh` and `listings.details` (step 4). Ask the lead agent to check
   `scout/scout/connectors/realtyapi_redfin_client.py`.
3. If only other paths changed, no action is necessary. Mark the alert as read.

## 6. The refresh time moved

The worker sets the refresh time after each refresh. If the time is wrong after a manual change, set it again
with step 3. To change the time of day, change the parameter `local_time` (format `HH:MM`):

```sh
./dc.sh exec -T db psql -X -U scout -d scoutguide -c \
  "update jobs.schedule set params = jsonb_set(params, '{local_time}', '\"05:15\"'), updated_at = now()
    where kind = 'listings.refresh'"
```

The new time applies after the next refresh. Set `next_due_at` with step 3 to apply it at once.
