# Runbook: turn on the Scouting journal (work package JRN-01)

The owner runs these steps on the Unraid host. An agent never runs them.

The worker writes the Scouting journal each day at 21:30 America/Denver (PLAN.md section 8.2). It sends one
Claude API request (Sonnet 5.5, effort low) only when new conversation summaries, notes or marks exist.
Each Sunday it also writes a short "week in review". The entries go to the chat thread "Scouting journal".
The cost is about 1.50 to 3 USD of API credit each month (estimate). The journal cap is 5 USD each billing
cycle (4 USD while route B of the agents is active).

After install, the journal sends no request:

- The provider row `anthropic-api` in `jobs.provider` is disabled (migration `0890_jrn_01_journal.sql`).
- The global pause `egress.global_pause` stops each provider (runbook `worker.md`, step 6).

## 0. Before you start

Check each item:

1. The worker runs (`worker.md`).
2. The release has the migrations `0840` (CH-1, the journal thread) and `0890` (JRN-01):

   ```sh
   cd /mnt/user/appdata/scout/ops
   q() { ./dc.sh exec -T db psql -X -At -U scout -d scoutguide -c "$1"; }
   q "select version from public.schema_migrations where version in ('0840', '0890') order by 1"
   ```

   The result must show `0840` and `0890`.
3. The Claude API key file exists: `/mnt/user/appdata/scout/secrets/anthropic_key` (owner action 2.7).
   The compose file mounts it at `/run/secrets/anthropic_key` in the worker only.
   Check that the file has one line: `wc -l /mnt/user/appdata/scout/secrets/anthropic_key`.
   Do not print the file.

## 1. Set the billing cycle day

The Scout caps count by the billing cycle of the API credit, not by the calendar month.

1. Find the day of the month when the API credit of the Claude plan refreshes (Claude Console, Billing).
2. Write it (a number from 1 to 28). Example for day 14:

   ```sh
   q "update ops.setting set value = '14'::jsonb, updated_by = 'owner' where key = 'ai.billing_cycle_day'"
   ```

3. If route B of the agents is active, set `ai.route_b_active` to `true`. The lower caps then apply.

## 2. Enable the provider row

```sh
q "update jobs.provider set enabled = true, updated_at = now() where key = 'anthropic-api'"
q "select key, enabled, hosts, path_prefixes, daily_request_budget from jobs.provider where key = 'anthropic-api'"
```

The result must show `t`, `{api.anthropic.com}`, `{/v1/messages}` and `300`.

## 3. Check the inputs (no request)

```sh
./dc.sh exec worker python -m scout.jobs.journal inputs
```

The command shows the input counts, the cost estimate, the cap and the spent cost. It sends no request.
If all counts are 0, add one typed note in the Scout app (Plan > Notes) first.

## 4. One live call (acceptance check "One live call passes")

```sh
./dc.sh exec worker python -m scout.jobs.journal run
```

This sends one paid request (estimate: less than 0.10 USD). Expected result:

1. The command prints `"status": "done"` with an `entry_id` and a `message_id`.
2. The Scout app shows one new message in Plan > Threads > "Scouting journal".
3. One usage row exists:

   ```sh
   q "select feature, model, input_tokens, output_tokens, cost_usd from ops.ai_usage order by id desc limit 1"
   ```

   The feature must be `journal`.
4. A second `run` on the same day prints `"status": "duplicate"` and sends no request.

Write the result in `docs/rebuild/phase-5-record.md` (date, status, cost). Do not copy the journal text.

If the status is `failed`, read the `error` field:

| Error | Action |
|---|---|
| `GlobalPauseOn` | Turn off the global pause (`worker.md`, step 6). |
| `ProviderDisabled` | Do step 2 again. |
| `Cannot read the Claude API key file` | Do item 3 of step 0. |
| `HTTP 401` | The key is not valid. Make a new key in the Console workspace `scout` and write the file again. |
| `HTTP 400` | Send the error and the date to the lead agent. The request format may have changed. |
| `journal cap` | The cap of this cycle is used. The journal starts again in the next cycle. |

## 5. Daily operation

- The worker queues the journal from 21:30 each day. A day with no new inputs sends no request.
- A failed run tries again after 15 minutes, 3 times at most each day.
- Pause the journal: `q "update ops.setting set value = 'true'::jsonb, updated_by = 'owner' where key = 'journal.paused'"`.
  Set `false` to start it again.
- A conflict with a locked profile item appears in the review list as `preference_conflict`.
  Accept applies the change. Reject keeps the locked item.

## 6. Roll back

1. Pause the journal (step 5).
2. Disable the provider row: `q "update jobs.provider set enabled = false where key = 'anthropic-api'"`.
