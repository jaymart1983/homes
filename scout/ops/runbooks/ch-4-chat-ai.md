# Runbook: the AI turn of the shared chat (work package CH-4)

This runbook turns on the Scout AI in the shared chat and runs the one live API test.
The owner runs each step on the Unraid server. An agent never runs these steps.

The chat AI uses the Claude API (Sonnet 5.5, effort `low`) from the worker container only.
Each request goes through the egress client (provider row `anthropic`, host `api.anthropic.com`, path `/v1/messages`).
The cost of each request goes to `ops.ai_usage` with the feature `chat` or `chat_summary`.
The production address of the app is `https://app.scoutguide.net`.

## 1. Before you start

- The worker runs (runbook `worker.md`). The helper `q` of `worker.md` section 4 is defined in your shell.
- The parser runbook `sub01-parser.md` is done. The worker has the API key file, and the provider `anthropic` is enabled.
- These migrations are applied: `0840_ch_1_chat.sql`, `0960_ch_3_chat_events.sql`, `0970_ch_4_chat_turn.sql` and `0980_ch_5_ai_settings.sql`.
- Check the table and the grant of this package:

  ```sh
  q "select has_table_privilege('scout_worker', 'core.chat_turn', 'INSERT'), has_table_privilege('scout_worker', 'ops.mcp_call', 'INSERT')"
  ```

  The result must be `t|t`.

## 2. Optional setting

The links in tool results use the production address `https://app.scoutguide.net`.
Set the worker variable `SCOUT_PUBLIC_ORIGIN` only if the app has a different address.

## 3. Live test (one time, about 0.05 USD of API credit, estimate)

The test sends two small chat requests with the real system text and the real tools.
The second request must read the prompt cache. The test writes two rows in `ops.ai_usage`. It writes no chat message.

```sh
./dc.sh exec -T worker python -m scout.jobs.chat_turn live-check
```

Expected output:

```text
Stop: end. Model: claude-sonnet-5-5. cache_read_input_tokens: 0.
Stop: end. Model: claude-sonnet-5-5. cache_read_input_tokens: <a number above 0>.
PASS: the second request read the prompt cache.
```

- `FAIL: no cache read.`: do not continue. Send the output to the build agent. A value of 0 means that the system text or the tools changed between the two requests.
- The first line can also show a number above 0. This occurs when you run the test two times in one hour.
- An error with HTTP 400 and the words "Schema is too complex": send the output to the build agent. The chat has 19 strict tools. The API limit is 20.

Write the result in `docs/rebuild/research/shared-chat-gate-tests.md` (work package CH-11).

## 4. Check in the app

1. Open `https://app.scoutguide.net` and open a chat thread.
2. Send `@scout which areas does Scout collect?`. A reply from "Scout" arrives.
3. Send `@scout remember that we want a basement`. A card appears. The reply tells you to tap Save. It does not say that the note is saved.
4. Tap Save. Open the Plan tab. The note is there, with your name and the mark "AI saved".
5. Send `@scout is the note saved?`. The reply says yes.

Check the cost and the cache:

```sh
q "select created_at, model, tool_rounds, input_tokens, cache_read_tokens, output_tokens, cost_usd, first_token_ms from ops.ai_usage where feature in ('chat', 'chat_summary') order by id desc limit 10"
```

`cache_read_tokens` must be above 0 from the second reply of a thread, when the replies are less than 5 minutes apart.

## 5. Limits that you must know

- The reply does not appear word by word yet. The egress client gives the full response to the worker in one piece. The reply appears when the model ends its answer. A later package can add a streamed read to the egress client.
- The **Stop** button has no API route yet. The worker stops a reply when the message gets the state `stopped`.
- The card "Request area report" fails with the text "This Scout build does not have this action yet" until the area report package (AI-8a) is merged.
- A data change from a chat card is stored with the client `mcp_other`, because `core.submission.client` has no value for the Scout chat yet.

## 6. Turn the chat AI off

Set each thread to the AI mode "Off" in the thread settings. Or stop all AI requests of the worker:

```sh
q "update jobs.provider set enabled = false where key = 'anthropic'"
```

The persons can still chat, pin and write notes.
