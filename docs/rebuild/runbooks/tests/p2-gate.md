# P2-GATE: phase 2 gate (owner)

Rules: `docs/rebuild/PLAN.md` section 13.4 (row P2-GATE) and sections 7.2 to 7.7. The owner MCP decision of 2026-11-14 applies: one write tool only (`send_to_scout`). Record file: `docs/rebuild/phase-2-report.md`.

## 1. Before you start

1. All phase 2 packages are done: MCP-00, MCP-01, MCP-02, CH-0, CH-6, SUB-01, AUD-01, CH-9, DL-01 and MCP-T.
2. Each person has the Scout connector in Claude and the Scout custom app in Gemini (owner actions 2.2 and 2.3).
3. Section 4 of `README.md` in this folder is done.
4. Write down the start time of the gate, for example `2026-12-20 18:00-07`. The SQL checks use it as `from`.
5. Time: about 1 hour for the owner and 20 minutes for the wife.

## 2. Tool list

1. Open MCP Inspector against `https://app.scoutguide.net/mcp`, as in MCP-00. Sign in as yourself.
2. List the tools.

Pass:

- The list has the read tools of PLAN.md section 7.2 and `send_to_scout`.
- No `write_note`, no `save_scouting_note`, no `submit_to_scout`, no `start_cloud_job`, no `request_listing_report`.
- Each read tool has `readOnlyHint: true`. `send_to_scout` has `readOnlyHint: false` and `destructiveHint: false`.

## 3. Agent token on `/mcp`

The `agent` user exists only from phase 5 (owner action 5.2). In phase 2 the MCP-02 test covers this check. The SQL check of section 6 shows that no agent call on `/mcp` passed.

From phase 5: sign in to MCP Inspector on `/mcp` as `agent`. Call `get_overview`. Pass: HTTP 403.

## 4. Rate limits of `send_to_scout`

1. In Claude on the web, start a new chat. Write: "@scout Send this test summary to Scout: rate test 1".
2. Approve the `send_to_scout` tap.
3. Repeat with "rate test 2" to "rate test 11" within one hour.
4. Pass: send 11 is refused with a rate-limit message. Sends 1 to 10 return `queued`.
5. Later on the same day, continue with "rate test 12" to "rate test 21". Wait for one hour after send 11 first.
6. Pass: send 21 of the day is refused.
7. After the test, archive the test notes in the Plan tab. Undo the test change sets in Recent changes if any exist.

## 5. Owner examples in Claude and Gemini

Example A (chat design 5a.6, with `send_to_scout`):

1. Your wife opens Gemini on her iPhone. She writes "@Scout what are the elementary schools like near Millcreek?".
2. She and Gemini agree that one school is very good. Gemini sends a summary with `send_to_scout`. She accepts the tap.
3. In the Scout Plan tab, check the new note. Pass: it shows her name, the client "Gemini" and the school.
4. In the explorer or the provenance drawer, check the actor of the note. Pass: `ai:<her user id>:gemini`.
5. Later, open Gemini on your phone. Write "@Scout tell me about <a Millcreek listing>".
6. Pass: the answer names your wife and the school reason.
7. Repeat steps 5 and 6 in Claude. Pass: the same.

Example B:

1. In Claude, write "@scout how many listings have I liked in this area and which should we go look at first?" while you share your location, or name the area.
2. Repeat in Gemini.
3. Pass for each client:
   - The read call carries a location (`lat`, `lon` or `area`).
   - The answer labels Scout facts and web facts. Each web fact has a source.
   - New facts arrive through `send_to_scout` (check the Review list or the Plan tab). The AI does not claim that Scout data changed.

## 6. Database checks

On the server, run:

```
/mnt/user/appdata/scout/ops/dc.sh exec -T db psql -X -U scout -d scoutguide -v ON_ERROR_STOP=1 \
  -v from='<gate start>' < /mnt/user/appdata/scout/owner-tests/sql/p2-gate.sql
```

Expected result:

| Check | Pass condition |
|---|---|
| Agent token calls on `/mcp` that were not forbidden | 0 |
| Tools called on `/mcp` in the window | Only read tools and `send_to_scout` |
| `send_to_scout` calls refused by a rate limit | 1 or more after section 4 |
| Most submissions of one person in one hour | 10 or less |
| Most submissions of one person in one day | 20 or less |
| Submissions by person and client | Both persons and both clients occur |

## 7. Record table

Copy into `docs/rebuild/phase-2-report.md`:

| Check | Date | Result | Pass |
|---|---|---|---|
| `/mcp` tool list | | _ read tools + `send_to_scout` | yes / no |
| Agent token 403 on `/mcp` | | MCP-02 test / Inspector | yes / no |
| `send_to_scout` call 11 in one hour refused | | | yes / no |
| Submission 21 in one day refused | | | yes / no |
| AI note actor `ai:<user id>:<client>` | | | yes / no |
| Example A in Gemini | | | yes / no |
| Example A in Claude | | | yes / no |
| Example B in Claude | | location, labels, `send_to_scout` | yes / no |
| Example B in Gemini | | location, labels, `send_to_scout` | yes / no |
| SQL checks | | | yes / no |
