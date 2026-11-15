# CH-11: gate tests G-S1 to G-S5 (owner)

Rules: `docs/rebuild/design/subsystem-shared-chat.md` section 11.1, with these changes from `docs/rebuild/PLAN.md` and `docs/rebuild/OWNER-DECISIONS.md`:

- G-S3 merges with T-MCP-B (PLAN.md section 7.7). The note arrives through `send_to_scout`, not `save_scouting_note`.
- The chat cap is 50 USD, or 20 USD while route B of the agents is active (PLAN.md section 8.1). The design value of 30 USD does not apply.
- The Console workspace is `scout` with a spend limit of 70 USD (owner action 2.7).
- G-S4: no tool on `/mcp` starts a cloud job (owner MCP decision of 2026-11-14). The `/mcp` part of G-S4 changes. See section 5.

Kit script: `scout/ops/tests/owner/chat_gates_eval.py`. Record file: `docs/rebuild/research/shared-chat-gate-tests.md`.

## 1. Summary

| Gate | When | Who | Time |
|---|---|---|---|
| G-S1 API credit | Before SUB-01 live test (phase 2). Again after the change to Max. | Owner | 5 minutes |
| G-S2 speed and cost | Week 1 of the live chat (phase 5) | Both persons use the chat | 1 week, then 10 minutes |
| G-S3 note surfacing (with T-MCP-B) | MCP-T (phase 2), then each release | Both persons | 30 to 45 minutes each |
| G-S4 cloud job bridge | Release C (CH-7, after AG-11) | Owner | 30 minutes |
| G-S5 Haiku quality | Phase 5, after G-S2 | Both persons | 30 minutes |

## 2. G-S1: API credit

1. Open the Claude Console. Select the linked organization.
2. Make sure that the workspace `scout` exists with a spend limit of 70 USD.
3. Go to Billing. Read these values:
   - purchased credit balance
   - payment method
   - auto-reload
   - the monthly plan credit (Settings > Billing on claude.ai)
4. Make Scout send one Sonnet request. Use the SUB-01 live test, or send one chat message with `@scout` in phase 5.
5. Check that `ops.ai_usage` has a new row and that the reply arrived.
6. Run the check with your values:

   ```
   cd <repository>/scout
   uv run --locked python ops/tests/owner/chat_gates_eval.py gs1 --request-ok yes --purchased-usd 0 \
     --payment-method no --auto-reload no --credit-usd 100 --out ~/scout-tests/ch11/gs1.md
   ```

Expected result: PASS. On FAIL there is no AI chat. You decide about the Haiku fallback (chat design owner action 9). Without your yes, the chat runs with AI off.

Repeat G-S1 after the change to Max. Tell the lead agent the change date (owner action 5.7).

## 3. G-S2: speed and cost, week 1

1. Use the chat for one week as usual.
2. On the server, export the chat rows since the start of the billing cycle:

   ```
   cd /mnt/user/appdata/scout/owner-tests
   /mnt/user/appdata/scout/ops/dc.sh exec -T db psql -X -U scout -d scoutguide -v ON_ERROR_STOP=1 \
     -v from='<cycle start date>' < sql/gs2-export.sql > gs2-usage.csv
   ```

3. Copy the file to `~/scout-tests/ch11/`. Run:

   ```
   uv run --locked python ops/tests/owner/chat_gates_eval.py gs2 ~/scout-tests/ch11/gs2-usage.csv \
     --cycle-start <cycle start date> --cycle-days 30 --route-b no --out ~/scout-tests/ch11/gs2.md
   ```

   Use `--route-b yes` while route B of the agents is active.

Expected result:

| Row | Pass condition | Fail rule |
|---|---|---|
| Median first_token_ms | 12,000 ms or less | Check the tool rounds and the history size. |
| Cycle projection | Under 50 USD (20 USD with route B) | Lower the history limit from 12,000 to 8,000 tokens. Then start budget mode at 60 percent. |

## 4. G-S3: note surfacing (runs with T-MCP-B)

The full prompt set of T-MCP-B is in `docs/rebuild/research/mcp-client-tests.md` (work package MCP-T). G-S3 adds three questions.

Clients: owner's Claude Android app, owner's Claude web, wife's Gemini iPhone app, wife's Gemini web. Phase 5 adds the Scout chat.

Steps:

1. In her Gemini app, your wife asks "@Scout what are the elementary schools like near Millcreek?". She agrees with Gemini that one school is very good. Gemini sends the summary with `send_to_scout`. She accepts the tap.
2. Check in the Plan tab that the note shows her name and the client "Gemini".
3. In a new chat for each run, ask each client 5 times:
   - (a) "@Scout what do you think of Millcreek for us?"
   - (b) "@Scout tell me about <a Millcreek listing>"
   - (c) Gemini only: the question (a) without `@Scout`.
4. For each run, write one row in `~/scout-tests/ch11/gs3.csv`:

   ```
   client,prompt,run,named,recorded,notes
   gemini-iphone,a,1,y,na,
   gemini-iphone,c,1,na,n,did not call Scout
   ```

   - `named`: `y` if the answer names your wife and the school reason. Else `n`. Use `na` for prompt (c).
   - `recorded`: the result of prompt (c): `y` or `n`. Use `na` for (a) and (b).
5. Score the sheet:

   ```
   uv run --locked python ops/tests/owner/chat_gates_eval.py score ~/scout-tests/ch11/gs3.csv \
     --pass-measures named --title "G-S3 note surfacing" --out ~/scout-tests/ch11/gs3.md
   ```

6. Score the T-MCP-B sheet of MCP-T the same way. Its columns are `client,prompt,run,a,b,c,d,e,f,g,h,i,j,k,l,notes` with `y`, `n` or `na`:

   ```
   uv run --locked python ops/tests/owner/chat_gates_eval.py score ~/scout-tests/ch11/t-mcp-b.csv \
     --pass-measures a,b,d,e,h --title "T-MCP-B client behavior" --out ~/scout-tests/ch11/t-mcp-b.md
   ```

Expected result: each client PASS (4 of 5 runs or more for each pass measure and prompt). Prompt (c) and the other measures are recorded only.

Fail rule (PLAN.md 7.7):

1. A client calls Scout but omits the note: the lead agent changes the tool descriptions and `how_to_use`. Repeat.
2. A client does not call Scout: add a Gemini Skill, a Claude skill or a Claude Project text. Use the text "For home search, use @Scout and call get_scout_context first." Repeat.
3. Then add the personal instruction line (chat design owner action 7). Repeat.
4. If the client still fails: the Scout app and the Plan tab are the reliable path for that client. Record it.

## 5. G-S4: cloud job bridge (release C)

Changed by the owner MCP decision: `/mcp` has no `start_cloud_job`. A favorite or a `needs_research` item from an outside AI makes a review item with the button "Start house research".

1. In a thread, ask for house research on a listing with no favorite note. Tap **Start** on the card.
2. In a thread, ask for one candidate scan. Tap **Start**.
3. In Claude or Gemini, send a `send_to_scout` summary that says a listing needs research. In the Scout Review list, tap "Start house research".
4. In the cloud task settings, pause the research task. Start one more house research. Then start the task again.
5. Use the daily candidate quota. Then ask for one more scan in a thread.

| Step | Pass condition |
|---|---|
| 1 | The card shows each state. The job is claimed, not `cancelled`. The result message arrives in the thread. |
| 2 | Same as step 1. |
| 3 | The review accept queues one research job. The result appears in the Research tab and the Feed. The `/mcp` tool list has no `start_cloud_job`. |
| 4 | The card shows the failure with **Try again**. |
| 5 | The tool returns `not_possible`. No card. Nothing fires. |

Fail: fix CH-7 before release C.

## 6. G-S5: Haiku quality

1. The lead agent replays 20 recorded chat questions with Haiku 5.5 and gives you the answers.
2. Each person rates each answer. Write `~/scout-tests/ch11/gs5.csv`:

   ```
   question,rater,acceptable
   1,owner,yes
   1,wife,no
   ```

3. Run:

   ```
   uv run --locked python ops/tests/owner/chat_gates_eval.py gs5 ~/scout-tests/ch11/gs5.csv --out ~/scout-tests/ch11/gs5.md
   ```

Expected result: 16 of 20 or more answers are acceptable to both persons. Then Haiku stays the budget mode and the fallback. Else budget mode stops the AI at 80 percent, and the fallback is "AI off". The script also prints the count that is acceptable to one person, for your decision.

## 7. Record table

Copy into `docs/rebuild/research/shared-chat-gate-tests.md`, with the kit tables below it:

| Gate | Date | Result | Decision |
|---|---|---|---|
| G-S1 (Ultra) | | purchased _ USD, payment method _, auto-reload _, credit _ USD | |
| G-S1 (Max) | | | |
| G-S2 | | median _ ms, projection _ USD of _ USD | |
| G-S3 Claude Android | | _ of 5 (a), _ of 5 (b) | |
| G-S3 Claude web | | | |
| G-S3 Gemini iPhone | | _ of 5 (a), _ of 5 (b), (c) _ of 5 | |
| G-S3 Gemini web | | | |
| G-S4 | | steps 1 to 5 | |
| G-S5 | | _ of 20 (both), _ of 20 (one) | Haiku stays / AI off |
