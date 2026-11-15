# Email Routing rules for scoutguide.net (PLAN.md row M2, section 11.4)

The lead agent or the owner sets these rules. A build agent does not change them.
The dashboard path is **scoutguide.net > Email > Email Routing > Routing rules**.
The lead agent can use the Cloudflare API with the Keychain token `scout-guide-cloudflare-token` (OWNER-DECISIONS.md, 2026-11-14). The deploy steps of the Worker are in `scout/ops/runbooks/mail-edge.md`.

## Parts

| Part | Value |
|---|---|
| New Email Worker | `scout-mail-edge` (`scout/ops/cloudflare/mail-edge/`) |
| R2 bucket | `scout-mail-inbound`, 30-day lifecycle rule (owner action 4.2) |
| Old Worker | The Worker of the old app. It writes to D1. Keep it until stage 3. |
| Backup address | One verified destination address (owner action 4.1). The Worker forwards to it only when the R2 write fails. |

A rule for a specific address has priority over the catch-all rule.

## Stage 1: tests (now, M2)

Keep each rule of the old Worker. Add only these two rules:

| Custom address | Action | Destination |
|---|---|---|
| `mailtest@scoutguide.net` | Send to a Worker | `scout-mail-edge` |
| `dmarc@scoutguide.net` | Send to a Worker | `scout-mail-edge` |

Note: `mailtest@` is not an account or an alias in Stalwart (M1 plan). So the Worker rejects it with
"No such user" until it is in the Stalwart directory and in `addresses.txt`. For the M2 tests, use `dmarc@`
(an alias of the owner account). Or add `mailtest` as an alias in M1 first (see the runbook, section 9).

## Stage 2: verify the destination address

**Email > Email Routing > Destination addresses**: add the backup address. Open the verification message
and confirm it. `message.forward()` works only to a verified destination address.

## Stage 3: the move (M11, after tests T1 to T6 pass, owner action 4.9)

Do these steps in this order:

1. Delete each rule for a specific address that points to the old Worker.
2. Set the catch-all rule to **Send to a Worker** > `scout-mail-edge`.
3. Delete the rule for `mailtest@` if it still exists.
4. Remove the old Worker and the old records (section 11.4 of PLAN.md, `subsystem-mail.md` section 7 step 11).

With the catch-all on the new Worker, each address of the domain reaches it. The Worker itself rejects
each address that is not in its list. So the address list must be correct before step 2
(runbook `mail-edge.md` section 5).

## Rules that must not change

- Do not set the catch-all to "Drop". A dropped message gives the sender no error.
- Do not route a second domain to `scout-mail-edge` unless its addresses are in `addresses.txt` and in Stalwart.
- Email Routing keeps its MX and SPF records locked. Do not change them.
