# Cloud job cards in the chat (CH-7)

The Scout chat can propose a cloud job. A person starts it with a tap. This runbook gives the owner checks.

## What the package does

- The chat AI tool `start_cloud_job` writes a proposal card. It writes no job.
- **Start** writes one `jobs.agent_job` row with `origin = 'chat'` and one watch row.
- Only the `worker` fires a job. The tap sends no request.
- The `worker` updates each job card in each maintenance step (about one time each minute).
- A done job writes one result message in each thread that watches it. Code builds the message. It makes no AI call.
- `start_cloud_job` is not on `/mcp` and not on `/mcp/agent`.

## Limits

| Job | Limit |
|---|---|
| House research | 10 fires each week for all origins together. Job 11 waits until Monday. |
| Candidate scan | 1 scan from a person each local day. It uses only the listing quota that the day left. |
| Proposal card | Open for 7 days. A later **Start** gives the state `expired`. |

- **Cancel** works only on a queued job that a person started in the chat.
- **Try again** works only on a failed card. It queues a new job inside the same limits.
- A tap is always necessary. The setting `chat.cloud_jobs_need_tap` has no effect.

## Before the first use

1. Complete `agents-fire.md`. The agents must fire from the Research button first.
2. Complete `ch-4-chat-ai.md`. The chat AI must answer in a thread.
3. Deploy the `app` image and the `worker` image of the same commit with `deploy.md`.

## Manual test in the app (owner, about 10 minutes)

Use `https://app.scoutguide.net`.

1. Open a thread. Write `@scout research the house at <address of a stored listing>`.
2. Make sure that a card with **Start** and **Not now** appears. Make sure that the reply does not say that the research runs.
3. Open Settings > Jobs. Make sure that no new agent job exists.
4. Tap **Start**. Make sure that the card "Queued" with **Cancel** appears.
5. Tap **Cancel**. Make sure that the card shows "Cancelled".
6. Ask again. Tap **Start**. Wait for the next minute.
7. Make sure that the card shows "Starting in the cloud" and then "Running".
8. Wait for the result message. Make sure that it shows the listing chip and the report summary.
9. Sign in as the other person. Make sure that the thread shows the same cards and no cloud session link.
10. Write `@scout scan for candidates`. Tap **Start**. Make sure that a second scan on the same day gives no card.

## SQL checks

Run these statements as `scout_explorer` in the Explorer.

```sql
-- Jobs that a person started in the chat, newest first.
SELECT id, kind, listing_id, params, state, attempts, not_before, error
  FROM jobs.agent_job WHERE origin = 'chat' ORDER BY id DESC LIMIT 20;

-- Threads that watch a job, with the text of the job card.
SELECT w.job_id, w.thread_id, m.body, m.state
  FROM jobs.agent_job_watch w JOIN core.chat_message m ON m.id = w.message_id
 ORDER BY w.job_id DESC LIMIT 20;
```

## Problems

| Sign | Cause | Action |
|---|---|---|
| The card stays "Queued" | The agents are paused, or the task has no trigger token | Read Settings > AI agents. Follow `agents-fire.md`. |
| The card shows "Waiting for plan limit" | No cloud session claimed the job in 30 minutes | Wait. The job fails after 3 attempts. Then tap **Try again**. |
| The card does not change | The `worker` does not run | Read `worker.md`. Look for the log line "The maintenance step 'chat job cards' failed". |
| The scan gives no card | The daily quota is used, or the pool has no new listing | Wait for the next day or the next scheduled run. |
