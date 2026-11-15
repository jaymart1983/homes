# Contract: live events of the shared chat (CH-3)

Parts: the `app` (sender), the web app (CH-8), the `worker` (CH-4, CH-7, CH-10).
Code: `scout/scout/api/events.py`, `scout/scout/core/chat/events.py`, `scout/scout/core/chat/presence.py`.
Schema: `scout/db/migrations/0960_ch_3_chat_events.sql`.

## 1. Request

`GET /api/events` with the session cookie. The response type is `text/event-stream`.

| Input | Meaning |
|---|---|
| Query `thread=<id>` | The thread that the client shows now. Optional. |
| Header `Last-Event-ID` | The last event id that the client got. The browser sends it on a reconnect. |
| Query `last_event_id=<id>` | The same value for a client that cannot set the header. |

- No full person session gives 401. An unknown thread gives 404.
- The stream ends when the session is revoked or expires (checked every 30 seconds).
- One comment line `: ping` arrives every 30 seconds.
- A person can have 6 streams. A seventh stream ends the oldest one.

## 2. Events

Each frame has `event:`, one `data:` line with JSON, and `id:` (not for `chat.delta` and not for a `ready` after a replay).

| Event | Data | Client action |
|---|---|---|
| `ready` | `heartbeat_s`, `replayed`, `thread_id` | Keep the `id` as the first event id. |
| `chat.message` | `thread_id`, `message` (the view of `GET /api/threads/{id}/messages`, with `can_edit`) | Add or replace the message with this `message_id`. |
| `chat.delta` | `thread_id`, `message_id`, `seq`, `text` | Append the text. A gap in `seq` means lost pieces. Wait for `chat.done`. |
| `chat.done` | `thread_id`, `message` (full final text) | Replace the message. Drop the appended pieces. |
| `chat.read` | `thread_id`, `user_id`, `person`, `last_read_id`, `updated_at` | Update "Seen by". |
| `chat.job` | `thread_id`, `message_id`, `message`, `job` (`job_id`, `kind`, `listing_id`, `state`, `not_before`, `attempts`, `error`, `finished_at`) | Replace the job card. |
| `plan.note` | `note_id`, `op`, `status`, `kind`, `thread_id`, `author_user_id`, `updated_at` | Load the note through `/api/plan`. No note text is in the event. |
| `chat.resync` | `reason` | Load the threads and the messages again through the REST API. |

Rules for the client (CH-8):

1. An event can arrive two times. Replace by `message_id`. Do not append a message two times.
2. Only a client with `thread=<id>` gets the `chat.delta` events of that thread.
3. Open a new stream when the shown thread changes. Close the stream when the page is hidden.
   The presence row then stops, and the push rules (CH-10) send a push.
4. Show each text as text. Do not render HTML.

## 3. Writers

- A database trigger writes each event except `chat.delta`. The writer needs no extra code.
- The worker writes streamed text with `scout.core.chat.events.write_delta(conn, thread_id, message_id, seq, text)`.
  Use an autocommit connection. Start `seq` at 0. Use the returned value as the next `seq`.
- Set `state = 'streaming'` on the AI message before the first delta. Set `done`, `stopped` or `failed` at the end.
  That update sends `chat.done`. An update that keeps `state = 'streaming'` sends no event.
- A NOTIFY payload on the channel `scout_chat` holds one row id only. Do not put text in a payload.

## 4. Presence

- `scout.core.chat.presence.is_present(conn, user_id, thread_id)` is true while the person has an open stream
  with `thread=<id>` and a heartbeat of 75 seconds or newer.
- The worker role can read `ops.chat_presence`. It cannot write it.

## 5. Owner check after the deploy

This check needs the live app at `https://app.scoutguide.net`. The build agent did not run it.

1. Sign in on the computer. Open the browser developer tools, tab "Network".
2. Open a chat thread. Find the request `events`.
3. Make sure that the response type is `text/event-stream` and that `ready` arrives at once (no buffer delay).
4. Leave the page open for 5 minutes. Make sure that a `: ping` line arrives about every 30 seconds
   and that the request stays open (Cloudflare Tunnel closes a silent response after about 125 seconds).
5. Post a message from the phone. Make sure that `chat.message` arrives on the computer in about 1 second.
