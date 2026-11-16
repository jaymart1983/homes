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

Two places can hold the key. The worker uses the first key that it finds:

1. Admin, Settings tab, "AI Service", "Claude API key" (OAUTH-UI). Scout stores the key encrypted in the database.
   The app and the worker need `SCOUT_AI_KEY_STORE_KEY` with the same value in `app.env` and `worker.env`.
   Make it with `openssl rand -base64 32`. It must differ from `SCOUT_SESSION_KEY` and `SCOUT_SECRET_STORE_KEY`.
   Then restart the app and the worker.
   Do not put `SCOUT_SECRET_STORE_KEY` in `worker.env`. ops.sh check S5 fails if you do.
   Without `SCOUT_AI_KEY_STORE_KEY`, Settings cannot store a key and the worker ignores the key in Settings.
   A key stored before 2026-11-16 used `SCOUT_SECRET_STORE_KEY`. Settings shows it as set with no last 4 characters.
   Enter the key again in Settings after you add `SCOUT_AI_KEY_STORE_KEY`.
2. The file secret `anthropic_key` (the steps below).

1. In the Claude Console, create the workspace `scout` with a spend limit of 70 USD (95 USD while route B is active).
2. Create one API key in the workspace `scout`.
3. Write the key into the file secret. Do not paste the key in a chat, a ticket or a log.
   The file exists already (`worker.md` section 2). Do not make a new file and do not use `install`, `cp` or `mv` on it.
   The worker container holds a bind mount of this file. A new file gets a new inode, and the worker then keeps the old empty file.
   Edit the file in place as root. Then set the owner and the mode again. The worker runs as uid 10001 and must own the file.

   ```sh
   f=/mnt/user/appdata/scout/secrets/anthropic_key
   test -f "$f" || echo "STOP: the file is missing. Do worker.md section 2 first."
   nano "$f"   # paste the key, save, exit
   chown 10001:10001 "$f"
   chmod 400 "$f"
   ls -ln "$f"
   ```

   The `ls -ln` output must show `-r--------` and `10001 10001`.

4. Make the worker container again, so that the worker reads the key: `./dc.sh up -d --force-recreate worker`.
   A plain `./dc.sh up -d worker` is not sufficient. It does not restart a container whose configuration did not change.
5. Check that the worker can read the file. The second command prints the size only, not the key:

   ```sh
   ./dc.sh exec -T worker test -r /run/secrets/anthropic_key && echo "ok anthropic_key" || echo "FAIL anthropic_key: do step 3 again"
   ./dc.sh exec -T worker sh -c 'wc -c < /run/secrets/anthropic_key'
   ```

   The size must be more than 0. If the size is 0 or the output is `Permission denied`, do steps 3 and 4 again.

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
