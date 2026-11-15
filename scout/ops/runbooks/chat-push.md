# Runbook: push rules of the shared chat (CH-10)

Work package CH-10. Design: `docs/rebuild/design/subsystem-shared-chat.md` section 6.
Code: `scout/scout/jobs/push_rules.py`. Tables: `ops.chat_push_cursor`, `ops.chat_push_window`
(migration `1010_ch_10_push_rules.sql`) and `ops.chat_push_held` (migration `1011_ch_10_push_held.sql`).

## 1. What the worker does

The worker runs the step "push rules" one time each minute, before the step "push" of MOB-01.
The step sends no request. It writes `ops.outbox` rows. The step "push" sends them through `scout.egress`.

| Event | Push to |
|---|---|
| A person posts a message | The other person, if that person has no open connection to the thread |
| Scout posts a reply or a proposal card | Each person with no open connection to the thread |
| A cloud job from the chat or from `/mcp` is done or failed | Both persons |
| A note from the other person | The other person, at most one push each hour, with the count |
| More than one event in 2 minutes for one thread | One push, with the count |

- A push holds a count, a display name and an app path. It holds no message text and no thread title.
- A push can come up to about 65 seconds after the event (one worker interval plus a 5-second hold).
- The journal thread gives no push. An edit gives no push.
- A read mark at the pushed message ends the 2-minute window.
- An open connection holds the push. It does not stop it. A hidden browser tab can keep the connection open.
  The push goes out when the connection ends, or 2 minutes after the message, if the person did not read it.

## 2. Before the test

1. Deploy the release with `scout/ops/runbooks/deploy.md`. dbmate applies migrations `1010` and `1011`.
2. Make sure that Web Push works on both phones (`scout/ops/runbooks/pwa-push.md`).
3. Open Jobs. Make sure that the provider `web-push` is on.

## 3. Manual test on both phones (owner)

Production address: `https://app.scoutguide.net`.

1. Close the Scout app on phone B. On phone A, post a message in a thread.
   Result: phone B shows "<name> sent a message." in 2 minutes or less. The lock screen shows no message text.
2. Tap the notification on phone B. Result: the thread opens.
3. Keep the thread open and visible on phone B. Post a second message on phone A.
   Result: phone B shows no notification, also after 3 minutes.
4. On a computer, open the thread as person B. Hide the tab (open an other tab). Post a message on phone A.
   Result: phone B shows a notification in about 3 minutes or less.
5. Close the app on phone B. Post two messages on phone A in 30 seconds.
   Result: phone B shows one notification. It can show "2 new messages."
6. Close the app on both phones. On a computer, write `@scout` with a question in a thread.
   Result: phone B shows "Scout replied." Phone A shows it too, if the thread is not open there.
7. On phone A, add a note in Plan > Notes. Result: phone B shows "1 new note."
8. Add two more notes on phone A in the same hour. Result: phone B shows no new notification.
   After the hour, phone B shows "2 new notes."
9. Start a house research job from Claude or Gemini (`/mcp`), or tap **Start** on a chat card.
   Result: both phones show "Research ready" or "The house research failed." at the end of the job.

## 4. Checks in the explorer

```sql
-- The position of the rules. updated_at moves one time each minute.
SELECT * FROM ops.chat_push_cursor;
-- The open windows.
SELECT * FROM ops.chat_push_window ORDER BY updated_at DESC;
-- The held pushes of a person with an open connection.
SELECT * FROM ops.chat_push_held ORDER BY created_at;
-- The last push rows. state: pending, sent, failed or dead.
SELECT id, user_id, state, last_error, payload->>'body' AS body, created_at
  FROM ops.outbox WHERE channel = 'push' ORDER BY id DESC LIMIT 20;
```

## 5. Faults

| Symptom | Cause | Action |
|---|---|---|
| `updated_at` of the cursor does not move | The worker is off, or the step fails | Read the worker log for "push rules". |
| Rows stay `pending` | No VAPID key, global pause, or provider `web-push` off | See `pwa-push.md`. |
| A row is `dead` with "The person has no push target." | The person has no enabled phone | Turn on notifications in Settings > Devices on the phone. |
| No push for a message | The person read the message, or the 2-minute window was open | No action. |
| A push comes about 2 minutes late | The person had a connection to the thread open, for example a hidden tab | No action. |

## 6. Stop the chat pushes

No switch exists for the chat pushes only. To stop all pushes, turn off the provider `web-push` in Jobs.
The rules still write rows. A row older than 24 hours is not sent.
