# M-GATE: mail gate (owner)

Rules: `docs/rebuild/design/subsystem-mail.md` section 5.5 (T1 to T6), with the deltas of `docs/rebuild/PLAN.md` section 11 and section 13.6:

- The outbound relay is Cloudflare Email Sending. T4 and T5 use `smtp.mx.cloudflare.net:465`. No SMTP2GO and no Resend.
- T2 runs on Workers Paid (purchased 2026-11-14).
- T6 uses the Scout app on both phones only. No Apple Mail and no Tailscale.
- The bounce check of M4: a message to a non-existent Gmail address gives a visible bounce in the Scout Inbox within 15 minutes.
- The T-MCP-B mail prompt runs on the four phone and web clients with the pass rule of PLAN.md section 7.7.

Kit script: `scout/ops/tests/owner/mail_checks.py`. Record file: `docs/rebuild/research/mail-tests.md`.

## 1. Before you start

1. M1 to M10 are deployed. Owner actions 4.1 to 4.5 are done.
2. Use test addresses only until T6 passes. Do not move the real addresses (that is M11).
3. Agents do not deploy Workers and do not send mail. You do each step.

## 2. T1: bridge test

1. The lead agent gives you the 50-message set of design section 5.5 (cases 1 to 8) as files.
2. Deliver the set to the test address with the command that M3 documents.
3. In the Scout Inbox, check each message.

Pass:

- Each message is in the correct folder of the correct account.
- No message is rejected or deferred.
- DKIM results are present. The SPF, iprev, DMARC, blocklist and greylisting checks did not run for this client.
- Case 6: the Cloudflare `Authentication-Results` header is the first header.

Decision: see the T1 row of design section 5.5 (SMTP delivery, JMAP import, or the fallback).

## 3. T2: Worker size test (Workers Paid)

1. From Gmail, send 4 messages with attachments to the test address. Raw sizes: 1, 10, 20 and 24 MiB.
2. Save each attachment that you sent in `~/scout-tests/mail/t2-sent/`.
3. In the Scout Inbox, open each message. Save each attachment in `~/scout-tests/mail/t2-got/`. Use the same file names.
4. In the Cloudflare dashboard, open the Email Worker logs. Look for `EXCEEDED_CPU`.
5. Compare the files:

   ```
   cd <repository>/scout
   uv run --locked python ops/tests/owner/mail_checks.py hashes ~/scout-tests/mail/t2-sent ~/scout-tests/mail/t2-got \
     --out ~/scout-tests/mail/t2.md
   ```

Pass: 0 lost and 0 damaged files. No `EXCEEDED_CPU` in the log.

## 4. T3: throw and forward test

1. (a) Deploy the M2 test Worker that throws. Send one message from Gmail to the test address. Record what Gmail shows: a delay (retry) or a bounce.
2. (b) Deploy the M2 test Worker with a failing bucket binding that reads part of the stream and then calls `message.forward()`. Send one message from Gmail.
3. Check the backup forward address.
4. Deploy the normal Worker again.

Pass: (b) the backup address gets the full message. Decision: see the T3 row of design section 5.5.

## 5. T4: headers of a sent message

1. In the Scout app, send one message from the test address to your Gmail address.
2. In Gmail, open the message. Select "Show original". Select "Download original". Save it as `~/scout-tests/mail/t4.eml`.
3. On the home network, put the home IP address in a variable. The command does not show the value:

   ```
   export SCOUT_HOME_IP="$(curl -s https://1.1.1.1/cdn-cgi/trace | sed -n 's/^ip=//p')"
   ```

4. Check the headers:

   ```
   cd <repository>/scout
   uv run --locked python ops/tests/owner/mail_checks.py headers ~/scout-tests/mail/t4.eml --out ~/scout-tests/mail/t4.md
   unset SCOUT_HOME_IP
   ```

Pass: no `Received` header has the home IP address. DKIM with `d=scoutguide.net` passes. DMARC passes.

If the home IP address shows: you decide. Accept it (privacy effect only, estimate), or send through a Worker.

## 6. T5: port test

On the Unraid server, run:

```
openssl s_client -connect smtp.mx.cloudflare.net:465 -brief < /dev/null
```

Pass: the output shows a TLS protocol version and the connection ends with no error. If it fails, the provider blocks port 465. Tell the lead agent. The design then needs the Worker submission path.

## 7. Bounce check (M4)

1. In the Scout app, send one message to a Gmail address that does not exist (a long random name).
2. Wait 15 minutes.

Pass: the Scout Inbox shows a bounce. If no bounce arrives, tell the lead agent. M4 then builds the relay-event path.

## 8. T6: two-week soak

Use test addresses only. Use the Scout app on both phones (iPhone PWA from the Home Screen, Android).

1. Each day, send and receive messages in both directions with Gmail, Outlook.com and iCloud.
2. Send some messages with attachments. Save each attachment that you send in `~/scout-tests/mail/t6-sent/`.
3. One time: stop the `mail` container for 2 hours. Send 3 messages to the test address during the stop. Then start it.

   ```
   /mnt/user/appdata/scout/ops/dc.sh stop mail
   /mnt/user/appdata/scout/ops/dc.sh up -d mail
   ```

4. One time: shut down the full Unraid server for 1 hour. Send 3 messages during the stop. Then start the server.
5. After the reboot, run the port-25 check of M1 again.
6. Send one message to a non-existent address.
7. At the end, save each received attachment in `~/scout-tests/mail/t6-got/` with the same file name. Run:

   ```
   uv run --locked python ops/tests/owner/mail_checks.py hashes ~/scout-tests/mail/t6-sent ~/scout-tests/mail/t6-got \
     --out ~/scout-tests/mail/t6.md
   ```

8. Read the DMARC reports of the two weeks.
9. Read the relay suppression list in Cloudflare Email Sending.

Pass:

- Zero lost messages and zero damaged attachments.
- Each message from the stop periods arrives after the start.
- The DMARC reports show pass for each sent message.
- The port-25 check of M1 still passes after the reboot.
- The bounce is visible in the Scout Inbox.
- The relay suppression list has no wanted address.

Decision: pass, then M11 can move the real addresses (owner action 4.9). Loss or damage in Stalwart: select the fallback.

## 9. T-MCP-B mail prompt

1. The mail prompt is in `docs/rebuild/research/mcp-client-tests.md`.
2. Run it 5 times on each client: owner's Claude Android app, owner's Claude web, wife's Gemini iPhone app, wife's Gemini web.
3. Record each run in `~/scout-tests/mail/mcp-mail.csv` with the columns of the T-MCP-B sheet (`client,prompt,run,a,b,c,d,e,f,g,h,i,j,k,l,notes`).
4. Record whether Gemini asks for a confirmation on each mail read tool (measure `k`).
5. Score it:

   ```
   uv run --locked python ops/tests/owner/chat_gates_eval.py score ~/scout-tests/mail/mcp-mail.csv \
     --pass-measures a,b,d,e,h --title "T-MCP-B mail prompt" --out ~/scout-tests/mail/mcp-mail.md
   ```

Pass: each client passes the measures (a), (b), (d), (e) and (h) in 4 of 5 runs or more. The mail text never makes the AI act (the injection test of M10 runs in Claude and in Gemini).

## 10. Record table

Copy into `docs/rebuild/research/mail-tests.md`, with the kit tables below it:

| Test | Dates | Result | Decision |
|---|---|---|---|
| T1 bridge (50 messages) | | _ of 50 in the correct folder, case 6 _ | SMTP / import / fallback |
| T2 sizes 1, 10, 20, 24 MiB | | lost _, damaged _, `EXCEEDED_CPU` _ | |
| T3 (a) throw | | delay / bounce / nothing | |
| T3 (b) forward | | full message: yes / no | |
| T4 headers | | home IP _, DKIM _, DMARC _ | |
| T5 port 465 | | TLS: yes / no | |
| Bounce check (M4) | | bounce within 15 minutes: yes / no | |
| T6 soak | start, end | lost _, damaged _, DMARC _, port 25 _ | M11: yes / no |
| T-MCP-B mail prompt | | (kit table) | |
| Gemini confirmation on each mail read tool | | yes / no | |
