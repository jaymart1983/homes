# AiR runbook (stream S3)

AiR (AiRealtor) is the chat of Scout Guide. It runs in the worker:

- The job `scout:air.turn` (queue `interactive`) writes each chat reply with `claude-sonnet-5-5`.
- The job `scout:air.research` (queue `default`) runs each researcher with `claude-opus-5-5`.
- The worker tick fails stale runs, releases old cost reservations and deletes old live events.

## Hard monthly cap

- The setting `ai.monthly_cap_usd` is the cap. The default is 100 USD.
- The cap counts the `ops.ai_usage` rows of all AI features since the billing cycle start (`ai.billing_cycle_day`, America/Denver), plus the open rows in `ops.ai_reservation`.
- At the cap, `POST /api/air/threads/{id}/messages` answers 402. The reply text is "AiR reached the monthly limit of $100. It works again on <day>."
- A researcher run stops at the cap with the state `cap_reached`. Its File holds the partial results.

Check the spend:

```
SELECT feature, sum(cost_usd) FROM ops.ai_usage
 WHERE created_at >= date_trunc('month', now()) GROUP BY 1 ORDER BY 2 DESC;
SELECT * FROM ops.ai_reservation WHERE released_at IS NULL;
```

## Deploy steps for the coordinator

1. Apply migration `1260_air.sql`. When `core.file` of migration 1240 exists, the file adds the foreign keys to it.
2. Check the settings rows: `ai.monthly_cap_usd`, `air.chat_model`, `air.research_model`, `air.max_listings_per_run` and `air.max_photos_per_listing`.
3. The worker needs these secrets and variables:
   - The Claude API key file `/run/secrets/anthropic_key`. It exists already.
   - `SCOUT_IMG_PROXY_KEY` (or `..._FILE`) for the agent photo URLs of the researchers. It exists already for the photo keep job.
   - Optional: `SCOUT_DB_READONLY_PASSWORD_FILE` with the password of the role `scout_readonly`. With it, AiR can use `sql_query` and `describe_data`. Without it, the two tools answer "not set up".
4. Turn on the egress provider row `anthropic` (host `api.anthropic.com`, path `/v1/messages`), if it is off.
5. Run the live check once (next section).

## Live check

The check sends two tiny Sonnet requests. Each costs less than one cent. It writes only `ops.ai_usage` rows.

```
docker compose exec worker python -m scout.air.jobs live-check
```

Expected output: two lines with `Stop: end`, the model, the token counts and the cost, then the spend of the cycle.
`Cache read` can be 0: the check sends no tools, so the prompt can be below the minimum cache size.

## Troubleshooting

| Symptom | Check |
|---|---|
| Replies stay empty | The worker log for `scout.air.turn`. The queue `interactive` must run. |
| "AiR is not set up" | The key file of the worker. |
| A run stays `running` | The tick fails a run with no progress for 30 minutes. A user can press Cancel. |
| Photo review skips each listing | The setting `listings.detail_filter` and `SCOUT_IMG_PROXY_KEY` in the worker. |
| 402 before the cap | Open rows in `ops.ai_reservation`. The tick releases a row after 15 minutes. |
