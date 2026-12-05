# Runbook: check the agent result tools on /mcp (work package AG-12)

The owner does these steps. An agent never runs them.

AG-12 adds four read tools on the couple endpoint `/mcp`: `list_candidates`, `get_research_report`,
`get_screen_criteria` and `get_job_status`. No tool on `/mcp` writes. A favorite, a "not for us" mark
and a "wrong finding" report from Claude or Gemini go through `send_to_scout` (work package SUB-01).

AG-12 also adds:

- The favorite hook `scout/scout/core/favorites.py`. A favorite in the Scout app queues one research job.
  A favorite from `send_to_scout` adds one review item "Start house research" and queues no job.
- The migration `0910_ag_12_couple_tools.sql`. A research job that becomes `done` writes one
  "Research ready" push message for each person into `ops.outbox`.

## 0. Before you start

1. The release has the migration `0910`:

   ```sh
   cd /mnt/user/appdata/scout/ops
   q() { ./dc.sh exec -T db psql -X -At -U scout -d scoutguide -c "$1"; }
   q "select version from public.schema_migrations where version = '0910'"
   ```

   The result must show `0910`.
2. Claude or Gemini is connected to `/mcp` (runbook `mcp-oauth.md`).

## 1. Check the tool list

1. In Claude, open the Scout connector settings.
2. Make sure that the list shows `list_candidates`, `get_research_report`, `get_screen_criteria`
   and `get_job_status`.
3. Make sure that each of these four tools is marked as read-only.
4. Make sure that the list has no `set_candidate_state`, `request_research` or `report_wrong_finding`.

## 2. Check the read tools

1. In a Claude chat, write: "@scout which candidates are new?"
2. Make sure that the answer names Scout as the source and has a link to `https://app.scoutguide.net/l/...`.
3. Write: "@scout what is the state of the research jobs?"
4. Make sure that the answer gives the job states. While `agents.paused` is on, the answer says
   that the agents are paused.

## 3. Check the favorite hook (after UI-01 and SUB-01 are deployed)

1. In the Scout app, mark one listing as a favorite.
2. Run this query. The result must show one job with origin `favorite` and state `queued`:

   ```sh
   q "select id, origin, state, not_before from jobs.agent_job where kind = 'favorite_research' order by id desc limit 1"
   ```

3. In a Claude chat, ask Claude to send a favorite of another listing to Scout with `send_to_scout`.
4. After the worker processes the submission, open Data > Review in the Scout app.
5. Make sure that one item "Start house research" exists for that listing and that no new job exists.
6. Tap "Start house research". Run the query of step 2 again. The result must show a job with origin `button`.

## 4. If a step fails

- A missing tool: make sure that the `app` container runs the new image. Restart the `app` container.
- No review item in step 3.5: check the submission state in Data > Review and the worker log.
- Do not change rows in `jobs.agent_job` by hand. Contact the lead agent with the job id.
