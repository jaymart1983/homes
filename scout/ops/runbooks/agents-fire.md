# Runbook: turn on the agent fires (work package AG-6)

The owner runs these steps on the Unraid host. An agent never runs them.

The worker fires the two Claude Code cloud tasks ("Scout favorite research" and "Scout candidate search")
with `POST https://api.anthropic.com/v1/claude_code/routines/<trigger id>/fire`. The request text is
`job:<id>` only. It holds no listing text. The worker is the only process that fires.

After install, the worker sends no fire:

- The setting `agents.paused` is on (migration of AG-1).
- The provider row `anthropic-agents` in `jobs.provider` is disabled (migration `0820_ag_6_agents_fire.sql`).
- The global pause `egress.global_pause` stops each provider (runbook `worker.md`, step 6).
- Work package L3 supplies the egress client. Before L3, the worker repairs the queue but fires nothing.

## 0. Before you start

Check each item:

1. The worker runs (`worker.md`).
2. The release has the migrations `0810` (AG-1) and `0820` (AG-6):

   ```sh
   cd /mnt/user/appdata/scout/ops
   q() { ./dc.sh exec -T db psql -X -At -U scout -d scoutguide -c "$1"; }
   q "select version from public.schema_migrations where version in ('0810', '0820') order by 1"
   ```

   The result must show `0810` and `0820`.
3. You did the owner actions 5.1 to 5.4 of PLAN.md section 16: the two cloud tasks exist, each with an
   API trigger. You have the trigger id (it starts with `trig_`) and the token of each task. The token is
   shown one time only.

Do not paste a token in a chat, a ticket, a commit or a shell command line.

## 1. Write the token files

The worker reads each token from a file secret at each fire. A new token thus works without a restart.

| Task | File on the host | File in the worker |
|---|---|---|
| Favorite research | `/mnt/user/appdata/scout/secrets/agent_trigger_favorite` | `/run/secrets/agent_trigger_favorite` |
| Candidate search | `/mnt/user/appdata/scout/secrets/agent_trigger_candidates` | `/run/secrets/agent_trigger_candidates` |

Compose file secrets outside swarm are bind mounts. They keep the owner and the mode of the host file
(`worker.md`, step 2). The worker runs as uid 10001 and gid 10001. Thus uid 10001 must own each file.
A file that the worker cannot read gives no fire. The worker log then shows one warning with the file name.

1. Make each file. Run the commands as root. The command reads the token without an echo and keeps it out
   of the shell history:

   ```sh
   SECD=/mnt/user/appdata/scout/secrets
   for t in favorite candidates; do
     printf 'Token of the %s task: ' "$t"; IFS= read -rs TOKEN; echo
     install -m 600 /dev/null "$SECD/agent_trigger_$t"
     printf '%s\n' "$TOKEN" > "$SECD/agent_trigger_$t"
     unset TOKEN
     chown 10001:10001 "$SECD/agent_trigger_$t"
     chmod 400 "$SECD/agent_trigger_$t"
   done
   ls -ln "$SECD"/agent_trigger_*
   ```

2. Check the `ls -ln` output. Each file must show `-r--------` and `10001 10001`.
   When you write a new token later, run the `chown` and `chmod` lines again.
3. Check that each file has one line: `wc -l "$SECD"/agent_trigger_*`. Do not print the files.
4. The compose file must mount the two files in the worker. If `scout/ops/compose.yml` does not list
   `agent_trigger_favorite` and `agent_trigger_candidates` under `services.worker.secrets` and under
   `secrets`, stop here. Tell the build team (follow-up of AG-6). Then deploy the release that has them.
   The entries are:

   ```yaml
   # services.worker.secrets
   - agent_trigger_favorite
   - agent_trigger_candidates
   # secrets
   agent_trigger_favorite:
     file: ${SCOUT_SECRETS_DIR:-/mnt/user/appdata/scout/secrets}/agent_trigger_favorite
   agent_trigger_candidates:
     file: ${SCOUT_SECRETS_DIR:-/mnt/user/appdata/scout/secrets}/agent_trigger_candidates
   ```

5. After step 4 of this runbook, check that the worker can read the files. Do not print them:

   ```sh
   for t in favorite candidates; do
     ./dc.sh exec -T worker test -r "/run/secrets/agent_trigger_$t" && echo "agent_trigger_$t: readable"
   done
   ```

## 2. Set the trigger ids

Replace `trig_FAVORITE` and `trig_CANDIDATES` with the two ids. An id is not a secret.

```sh
q "insert into ops.setting (key, value, updated_by)
   values ('agents.triggers', '{\"favorite\": \"trig_FAVORITE\", \"candidates\": \"trig_CANDIDATES\"}', 'owner')
   on conflict (key) do update set value = excluded.value, updated_by = 'owner', updated_at = now()"
q "select value from ops.setting where key = 'agents.triggers'"
```

The worker ignores an id that does not start with `trig_`. A task with no valid id or no token file fires
nothing. Its jobs stay in the queue, and the log shows one warning.

## 3. Set the plan

The setting `agents.plan` selects the caps (PLAN.md section 8.3, subsystem-ai-agents.md section 9.3):

| Value | Main queue each day | Backlog each day | Verify list | Orchestrator of the candidate task | Candidate fire |
|---|---|---|---|---|---|
| `ultra` (install value) | 30 | 10 | 8 | Opus 5.5 | after the pool build |
| `max` | 15 | 0 | 6 | Sonnet 5.5 | 05:30 local time or later |

Favorite research: 10 jobs each week on both plans. Job 11 waits until Monday 00:00 (America/Denver).

At the change to the Max plan (about 2026-12-14, owner action 5.7):

```sh
q "update ops.setting set value = '\"max\"', updated_by = 'owner', updated_at = now() where key = 'agents.plan'"
```

Also change the model of the candidate task to Sonnet 5.5 in claude.ai. Scout cannot change it.
A missing or bad value of `agents.plan` gives the `max` caps.

## 4. Turn on the fires

1. Turn on the provider row:

   ```sh
   q "update jobs.provider set enabled = true, updated_at = now() where key = 'anthropic-agents'"
   ```

2. The global pause must be off (`worker.md`, step 6).
3. Turn the agent pause off:

   ```sh
   q "update ops.setting set value = 'false', updated_by = 'owner', updated_at = now() where key = 'agents.paused'"
   ```

## 5. Checks

```sh
q "select id, kind, origin, state, attempts, not_before, fired_at, error from jobs.agent_job order by id desc limit 10"
q "select host, status_code, outcome, at from jobs.request_log where provider_key = 'anthropic-agents' order by at desc limit 10"
q "select kind, title, created_at from ops.notification where kind like 'agents.%' order by id desc limit 10"
```

- A fired job has the state `fired`, a `fired_at` time and a session URL.
- The ledger shows only the host `api.anthropic.com` for the provider `anthropic-agents`.
- `./dc.sh logs --tail 50 worker | grep -i agent` shows the fires. No log line shows a token.

## 6. Notices and what to do

| Notice | Cause | Action |
|---|---|---|
| `Trigger token invalid` | HTTP 401, 403 or 404. The token is not valid, or the task was deleted. The worker set `agents.paused`. | Make a new token for the task in claude.ai. Write it with step 1. Then do step 4.3. |
| `Agent task ... refused a fire` | HTTP 400. The task is probably paused in claude.ai. The job failed. | Turn the task on in claude.ai. Queue the job again ("Research again"). |
| `Agent job ... failed` | 3 attempts. The session did not claim the job, the lease ended, or the fire request got no clear answer (HTTP 5xx, a timeout or a network error). The notice has the last session URL. | Open the session URL in claude.ai and read the cause. The plan limit is a frequent cause. Look for sessions in claude.ai that started without a claim. |
| `Agent fire limit reached` | The worker sent `daily_request_budget` fires today (60 after install). A fire loop can cause this. | Read the jobs and the worker log (step 5). The fires start again at 00:00 local time. To stop them now, do step 7. |
| `Candidate search paused` | 3 candidate jobs failed in sequence. The worker set `agents.candidates_paused`. | Find the cause. Then turn it off: `q "update ops.setting set value = 'false', updated_by = 'owner', updated_at = now() where key = 'agents.candidates_paused'"`. |

HTTP 429 is not an error. The job waits for the `Retry-After` time (5 minutes if the header is missing) and
fires again. HTTP 429 does not count as an attempt.

HTTP 5xx, a timeout and a network error can start a cloud session with no clear answer. Each one counts as
an attempt and sets `fired_at`. The job waits 5 minutes (the `Retry-After` time for HTTP 503) and fires
again. Attempt 3 gives `failed` and the notice `Agent job ... failed`.

The worker also stops all fires for the rest of the local day when the ledger has `daily_request_budget`
requests of the provider `anthropic-agents` today. Change the limit with this command. A null value gives
the code limit of 60:

```sh
q "update jobs.provider set daily_request_budget = 60, updated_at = now() where key = 'anthropic-agents'"
```

## 7. Stop the fires

```sh
q "update ops.setting set value = 'true', updated_by = 'owner', updated_at = now() where key = 'agents.paused'"
```

The worker reads the pause before each fire. The repair rules still run: a `fired` job without a claim after
30 minutes and a `claimed` job with an expired lease go back to `queued`. Attempt 3 gives `failed`.
Pause the agents when your weekly usage meter is above 80 percent before the reset (owner action 5.8).
