# Runbook: compose screen checks (work package M7b)

This runbook gives the manual checks of the compose screen on the live app.
The owner does each step. An agent does not do these steps.

Automated checks cover the same rules with a mock mail API and a fake mail server:

| Check | Command |
|---|---|
| Browser checks of the compose screen | `scout/web/e2e/run.sh compose.spec.ts` |
| Service checks (limit, SHA-256, one message, Trash) | `cd scout && uv run --locked pytest tests/mail/test_compose_screen.py tests/mail/test_compose.py` |

## Before you start

1. Complete the runbooks `mail.md`, `mail-relay.md` and `mail-send.md`.
2. Deploy the `app` image that contains M7b with `deploy.md`.
3. Open `https://app.scoutguide.net` and log in. Do each check on the desktop browser, on the Android phone and on the iPhone.
4. Have one outside mailbox that you can read, for example a Gmail account.

## Check 1: a draft survives a page reload

1. Open Mail. Select "Write".
2. Type one address in "To". Select "Cc Bcc" and type one address in "Cc".
3. Type a subject and three lines of text.
4. Select "Attach" and select one small file.
5. Wait until the text "Saved" shows near the top.
6. Reload the page.
7. Pass: the recipients, the subject, the text and the attachment show again.
8. Open the folder "Drafts". Pass: exactly one draft with this subject exists.

## Check 2: a large attachment arrives with an equal SHA-256

The limit for the attachments of one message is 17 MiB (17,825,792 bytes).
The design says 18 MiB. The relay limit of work package M4 gives the smaller value (`scout/contracts/mail-relay.json`).

1. On the Mac, make a file of exactly 17 MiB and record its hash:

   ```sh
   head -c 17825792 /dev/urandom > /tmp/scout-17mib.bin
   shasum -a 256 /tmp/scout-17mib.bin
   ```

2. Write a new message to the outside mailbox. Attach `/tmp/scout-17mib.bin`. Wait for "Saved". Select "Send".
3. Pass: the screen shows "Sent".
4. Download the attachment from the outside mailbox. Run `shasum -a 256` on the downloaded file.
5. Pass: the two hash values are equal.
6. Make a file of 18 MiB (`head -c 18874368 /dev/urandom > /tmp/scout-18mib.bin`). Attach it to a new message.
7. Pass: the screen shows that the file is too large. No upload starts.
8. If Gmail refuses the 17 MiB message, record the bounce text in `docs/rebuild/research/mail-tests.md`. Then tell the lead agent. The compose limit must go down.

## Check 3: two fast clicks on "Send" give one message

1. Write a new message to the outside mailbox with a unique subject.
2. Double-click "Send" as fast as possible.
3. Pass: the outside mailbox gets exactly one message with this subject.
4. Pass: the folder "Sent" has exactly one message with this subject. The folder "Drafts" has none.

## Check 4: reply, reply all and forward

1. Send a message from the outside mailbox to your Scout address. Wait until it shows in the Inbox.
2. Open the message. Select "Reply". Type one line. Select "Send".
3. Pass: Gmail shows the reply in the same conversation.
4. Open the message again. Select "Forward". Type the outside address in "To". Select "Send".
5. Pass: the outside mailbox gets a message with "Fwd:" in the subject and the header block of the first message.
6. Note: release 1 does not include the attachments of a forwarded message. The screen says so.

## Check 5: delete

1. Open a message in the Inbox. Select "Delete".
2. Pass: the message is in the folder "Trash".
3. Open the message in "Trash". Select "Delete forever". Confirm.
4. Pass: the message is in no folder. A search for its subject finds nothing.

## Check 6: phone layout

1. On each phone, open the compose screen.
2. Pass: no horizontal scroll. Each control is easy to tap. The keyboard does not hide the "Send" control after a scroll to the top.

## Check 7: a draft with an attachment stays good for more than 1 hour

A mail server can remove an uploaded file that no message uses after 1 hour (RFC 8620 section 6).
The automated tests use a fake mail server for this rule. This check proves it on the real Stalwart server.

1. Write a new message to the outside mailbox. Attach one small file. Wait for "Saved".
2. Select "Back". Open the folder "Drafts". Open the draft again.
3. Change the text. Wait for "Saved".
4. Change the text again. Wait for "Saved".
5. Keep the screen open. Wait more than 1 hour.
6. Change the text again. Wait for "Saved".
7. Pass: no error text shows. The text "An attachment does not exist on the mail server" must not show.
8. Select "Send".
9. Pass: the screen shows "Sent". The outside mailbox gets one message with the attachment and the last text.
10. If a step fails, record the error text and the step number. Then tell the lead agent.

## Check 8: a save with no connection

1. Write a new message. Type a subject. Wait for "Saved".
2. Set the phone to airplane mode. Type one line of text.
3. Pass: the screen shows "Not saved" and an error text.
4. Select "Back". Pass: the screen asks before it leaves. Select "Cancel". The text is still on the screen.
5. Set airplane mode to off. Do not type.
6. Pass: the screen shows "Saved" in 30 seconds or less.

## Record

Write the result of each check, with the date and the device, in `docs/rebuild/research/mail-tests.md`.
