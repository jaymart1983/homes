# Runbook: Scout AI submission parser (work package SUB-01)

This runbook turns on the Scout AI parser of `send_to_scout` submissions and runs the one live API test.
The owner runs each step on the Unraid server. An agent never runs these steps.

The parser uses the Claude API (Sonnet 5.5, effort `low`) from the worker container only.
Each request goes through the egress client (provider row `anthropic`, host `api.anthropic.com`, path `/v1/messages`).
The cost of each request goes to `ops.ai_usage` with the feature `parser`.

## 1. Before you start

- The worker runs (runbook `worker.md`).
- Migration `0270_sub01_submissions.sql` is applied. Check: `q "select key, enabled from jobs.provider where key = 'anthropic'"`. The result must be `anthropic|f`.
- The helper `q` of `worker.md` section 4 is defined in your shell.

## 2. Store the API key (owner action 2.7)

1. In the Claude Console, create the workspace `scout` with a spend limit of 70 USD (95 USD while route B is active).
2. Create one API key in the workspace `scout`.
3. Write the key into the file secret. Do not paste the key in a chat, a ticket or a log.

   ```sh
   install -m 600 -o root -g root /dev/null /mnt/user/appdata/scout/secrets/anthropic_key
   nano /mnt/user/appdata/scout/secrets/anthropic_key   # paste the key, save, exit
   ```

4. Restart the worker, so that Docker mounts the new secret: `./dc.sh up -d worker`.
5. Check that the worker sees the file. The command prints the size only, not the key:

   ```sh
   ./dc.sh exec -T worker sh -c 'wc -c < /run/secrets/anthropic_key'
   ```

## 3. Check the settings

```sh
q "select key, value from ops.setting where key in ('ai.billing_cycle_day', 'ai.route_b_active', 'submissions.important_fields')"
```

- `ai.billing_cycle_day`: the day of the month when the API credit of the Claude plan refreshes (1 to 28).
  Set the correct day: `q "update ops.setting set value = '<day>', updated_by = 'owner', updated_at = now() where key = 'ai.billing_cycle_day'"`.
- `ai.route_b_active`: `false`. While it is `true`, the parser cap is 6 USD and the journal cap is 4 USD.
- `submissions.important_fields`: `["price", "status"]`. A correction of these fields always goes to the review list.

Caps of each billing cycle (code: `scout/scout/ai/budget.py`): parser 10 USD, journal 5 USD (reserved).
The parser counts only its own rows, so it cannot use the journal cap.

## 4. Turn the provider on

The global pause must be off (`worker.md` section 6). Then:

```sh
q "update jobs.provider set enabled = true, updated_at = now() where key = 'anthropic'"
```

To stop all parser requests at once, set `enabled = false` again. Queued submissions then fail with the
outcome code `egress_refused`. Scout still stores each summary as a note.

## 5. The live test (acceptance check "One live API call passes")

```sh
./dc.sh exec -T worker python -m scout.jobs.submission_parse live-check
```

Expected output: `Outcome: ok. Model: claude-sonnet-5-5. Items: <n>. Cost: <about 0.01 to 0.05> USD.`
The command writes one `ops.ai_usage` row and no other data.

Then check the ledger and the usage row:

```sh
q "select provider_key, host, outcome, status_code from jobs.request_log where provider_key = 'anthropic' order by id desc limit 1"
q "select feature, model, cost_usd, price_known from ops.ai_usage order by id desc limit 1"
```

Write the outcome, the cost and the time in `docs/rebuild/phase-2-record.md`.

If the outcome is not `ok`:

| Output or log | Cause | Action |
|---|---|---|
| `Claude API key file ... does not exist` | No file secret | Repeat section 2. |
| `egress_refused` in the log | Provider off or global pause on | Repeat section 4. |
| HTTP 401 | Wrong key | Create a new key in the workspace `scout`. Repeat section 2. |
| HTTP 400 with `fallbacks` or the beta header | The API changed | Tell the lead agent. Do not edit code on the server. |
| `The parser cap is used up` | The cap of this cycle is used | Wait for the next cycle, or check `ai.billing_cycle_day`. |

## 6. End-to-end test with a phone AI

1. In Claude or Gemini, ask: "Save what we learned to Scout" (prompt `save_what_we_learned`).
2. The AI calls `send_to_scout`. The result says `queued`.
3. Within one minute, check: `q "select id, state, outcome_code from core.submission order by id desc limit 1"`.
   The state must be `applied`, `partly_applied` or `in_review`. The outcome code must be `ok`.
4. Open the Plan tab. The summary note shows with the person, the AI client and the time.
5. Open the Data page, Review list. Each price or status correction waits there.
6. Open Recent changes. The change set of the submission has one Undo button.
