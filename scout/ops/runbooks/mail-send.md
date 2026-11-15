# Runbook: send mail from the Scout app (work package M7a)

The owner does these checks. An agent never does them.
After M7a, the `app` container can save drafts, upload attachments and send mail through Stalwart and
Cloudflare Email Sending. The compose screen comes in M7b. Until then, use the browser console steps below.

Design: `docs/rebuild/design/subsystem-mail.md`, sections 6.1, 9.2 and 13 (M7a).

## 0. Before you start

Check each item:

1. The runbooks `mail.md` (M1), `mail-relay.md` (M4) and `mail-api.md` (M5a) are done.
2. The deployed release has migration `0760_m7a_mail_send.sql`. `deploy.sh` applies it.
3. You are signed in at `https://app.scoutguide.net` as one of the two people.

No new secret and no new setting is necessary.

## 1. What the backend does

| Route | Function |
|---|---|
| `GET /api/mail/compose/limits` | The compose limits. |
| `POST /api/mail/uploads` | Stores one attachment file. The body is the file. |
| `POST /api/mail/drafts` | Saves a draft. `replace_id` replaces an earlier draft. `reply` names the answered message. |
| `GET /api/mail/drafts/{id}` | Reads one draft. |
| `DELETE /api/mail/drafts/{id}` | Removes one draft. |
| `POST /api/mail/send` | Sends one draft one time. |
| `DELETE /api/mail/messages/{id}` | Removes a message that is in Trash. |

Rules:

- The sender is always the address of the signed-in person. The shared `alerts` mailbox never sends.
- The attachment limit is 17 MiB for each message. The message limit is 24 MiB. The relay limit is 25 MiB.
- The send limit is 50 messages in 24 hours for each person.
- The table `ops.mail_send` has one row for each send. It holds no address and no text.

## 2. Send a first message (browser console)

Open `https://app.scoutguide.net` and sign in. Open the browser console (F12). Paste this code.
Change the address to a mailbox that you can read, for example your Gmail address.

```js
const csrf = document.cookie.split("; ").find((c) => c.includes("csrf")).split("=")[1];
const post = (path, body) =>
  fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf },
    body: JSON.stringify(body),
  }).then((r) => r.json());
const draft = await post("/api/mail/drafts", {
  to: [{ email: "YOUR-ADDRESS@gmail.com" }],
  subject: "Scout send check",
  body: "First message from the Scout app.",
});
console.log(draft);
console.log(await post("/api/mail/send", { draft_id: draft.draft_id }));
console.log(await post("/api/mail/send", { draft_id: draft.draft_id }));
```

The CSRF cookie is `__Host-scout_csrf`. The header is `X-CSRF-Token`.

Pass:

1. The first send answer is `{"status": "sent", "duplicate": false, ...}`.
2. The second send answer is `{"status": "sent", "duplicate": true, ...}`.
3. Gmail shows exactly one message.
4. In Gmail, "Show original" shows SPF pass, DKIM pass with `d=scoutguide.net` and DMARC pass.

## 3. Reply check (M7a check 1)

1. Send a message from Gmail to your Scout address. Wait until it is in the Scout Inbox.
2. Open `https://app.scoutguide.net/api/mail/threads`. Find the thread. Copy its `email_id`.
3. In the console, save and send a reply. Use the `post` function of step 2:

   ```js
   const reply = await post("/api/mail/drafts", {
     to: [{ email: "YOUR-ADDRESS@gmail.com" }],
     subject: "Re: THE SUBJECT OF THE GMAIL MESSAGE",
     body: "Reply from the Scout app.",
     reply: { account: "own", email_id: "THE-EMAIL-ID" },
   });
   console.log(await post("/api/mail/send", { draft_id: reply.draft_id }));
   ```

Pass:

1. Gmail shows the reply in the same conversation as the first message.
2. "Show original" in Gmail shows the headers `In-Reply-To` and `References` with the Message-ID of the Gmail message.

## 4. Bounce check (M7a check 4, the same check as `mail-relay.md` section 8)

1. Send a message to an address that does not exist, for example `scout-no-such-user-2026@gmail.com`.
   Use the code of step 2 with that address.
2. Wait 15 minutes at most. Open `https://app.scoutguide.net/api/mail/threads`.

Pass: the Inbox has a bounce message, for example "Failed to deliver message" or
"Delivery Status Notification (Failure)".

If no bounce arrives in 15 minutes:

1. Open the Email Sending activity log of `scoutguide.net` in the Cloudflare dashboard. Record the status of the message.
2. Tell the lead agent. The lead then starts the build of the relay-event path (`scout/scout/mail/relay_events.py`).
   M7a did not build this file, because the design builds it only when this check fails.

## 5. Problems

| Answer | Cause | Action |
|---|---|---|
| 409 "The draft is in the send step" | A send of this draft started and has no result yet. | Wait 2 minutes. Send again. The app sends nothing a second time if the first send worked. |
| `"status": "sending"` | Another request sends this draft now, or an earlier request lost the answer of the mail server. | Wait 2 minutes. Send again. |
| 413 | The attachments are above 17 MiB or the message is above 24 MiB. | Remove an attachment. |
| 422 "The mail server refused ..." | Stalwart refused the submission. The draft is saved. | Read the text. Correct the draft. Send again. |
| 429 | 50 messages in 24 hours. | Wait. |
| 502 or 503 | The mail container is down or refuses the app key. | Read `mail-api.md`, section "Problems". |

To see the send records (no address, no text):

```sh
./dc.sh exec -T db psql -X -U scout -d scoutguide -c \
  "SELECT id, account_slot, status, attempts, recipient_count, message_bytes, error_type, claimed_at, finished_at
     FROM ops.mail_send ORDER BY id DESC LIMIT 20"
```

A row that stays in `sending` for more than 10 minutes means that a send request lost the answer of the mail
server. Open the Sent folder. If the message is there, the send worked. The next send request for that draft
corrects the row.
