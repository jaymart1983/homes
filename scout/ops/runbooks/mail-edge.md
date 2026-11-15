# Runbook: Email Worker `scout-mail-edge` and R2 (work package M2)

The lead agent or the owner does these steps. A build agent does not deploy.
The lead agent uses the Keychain token `scout-guide-cloudflare-token` (OWNER-DECISIONS.md, 2026-11-14, Cloudflare deploys).
The Unraid steps of section 5 step 1 are owner steps. An agent does not use SSH.

## 1. What the Worker does

- Email Routing gives each inbound message to the Worker. The Worker has only an email handler. It has no HTTP route.
- The Worker checks the envelope recipient. It uses lower case and removes the text after `+` for the check only.
- An unknown recipient gets a permanent reject with the text "No such user".
- A known recipient: the Worker writes the raw bytes, with no change, to the R2 bucket `scout-mail-inbound`.
  - Key: `inbound/<UTC time>-<random>.eml`, for example `inbound/20261114T183005123Z-0123...cdef.eml`.
  - Metadata: `mail-from` (a null sender is `<>`), `rcpt-to` (with the `+tag`), `raw-size`, `received-at`, `edge-version`.
  - The contract for the ingest job (M3) is `scout/contracts/mail-edge-object.json`.
- If the R2 write fails, the Worker forwards the message to the backup address. If the forward also fails, the Worker throws.
- The Worker never calls the home server. With the home server off, mail still goes into R2. The ingest job (M3) pulls it later.
- If the secret `VALID_ADDRESSES` is missing or not valid, the Worker stores each message and logs an error. It does not reject mail because of a setup error.

Code:

| File | Content |
|---|---|
| `scout/ops/cloudflare/mail-edge/src/edge.ts` | The rules |
| `scout/ops/cloudflare/mail-edge/src/index.ts` | The Worker entry |
| `scout/ops/cloudflare/mail-edge/wrangler.toml` | Name, R2 binding, no route |
| `scout/ops/cloudflare/mail-edge/addresses.txt` | The address list in template form |
| `scout/ops/cloudflare/mail-edge/sync-addresses.py` | Makes the value of `VALID_ADDRESSES` and compares it with Stalwart |
| `scout/ops/cloudflare/mail-edge/t3/` | Two test Workers for test T3. Delete them after the test. |
| `scout/ops/cloudflare/routing-rules.md` | The Email Routing rules |
| `scout/ops/ci/mail-edge.sh`, `scout/ops/ci/check-mail-addresses.sh` | CI checks |

## 2. Safety rules

1. Do not put an address or a token in `wrangler.toml`. Personal addresses go into Worker secrets only.
2. Do not make a `.dev.vars` file in the Worker folder. CI fails if the file exists.
3. Do not set the catch-all rule to the new Worker before section 5 is done and the tests T1 to T6 pass.
4. Do not give the `scoutguide.net` addresses to a bank, a lender or a title company before T6 passes.

## 3. What you need

- Owner action 4.1 is done: you know the two personal addresses and the backup address (for example a Gmail address).
- Owner action 4.2 is done: the R2 bucket `scout-mail-inbound` exists with a 30-day lifecycle rule.
- Workers Paid is active (owner decision, 2026-11-14).
- M1 is done: `apply-config.sh` ran on the Unraid host and Stalwart has the four accounts.
- A Mac with Node 26.13 or later and the repository.
- Wrangler `4.156.0` (published 2026-10-29). Each command uses `npx --yes wrangler@4.156.0`.

On the Mac, go to the Worker folder for each command below:

```sh
cd scout/ops/cloudflare/mail-edge
```

Sign in with one of these two options:

- Token (lead agent or owner). Put the Keychain token in front of each wrangler command.
  The command does not print the token. Do not use `export` and do not write the token to a file.

  ```sh
  CLOUDFLARE_API_TOKEN="$(security find-generic-password -s scout-guide-cloudflare-token -w)" npx --yes wrangler@4.156.0 deploy
  ```

  The commands below show the short form `npx --yes wrangler@4.156.0 ...`. Add the same
  `CLOUDFLARE_API_TOKEN="$(...)"` prefix to each one.
- Browser sign-in (owner only). Run this command one time. Then use the short form.

  ```sh
  npx --yes wrangler@4.156.0 login
  ```

## 4. Deploy the Worker

```sh
npx --yes wrangler@4.156.0 deploy
```

The output must show the binding `env.INBOUND (scout-mail-inbound)` and no route. No mail reaches the
Worker until section 7.

## 5. Set the address list (VALID_ADDRESSES)

Do this step at the first deploy. Do it again after each change of a Stalwart account or alias.

1. Owner step. On the Unraid host, write the Stalwart directory and the three names to two files.
   The files have no secret. `apply-config.sh --render` changes nothing.

   ```sh
   cd /mnt/user/appdata/scout/ops
   bash mail/stalwart/apply-config.sh --render | grep -E '"object":"(Domain|Account)"' > /tmp/scout-directory.ndjson
   grep -E '^MAIL_(DOMAIN|OWNER_NAME|WIFE_NAME)=' /mnt/user/appdata/scout/env/mail.env > /tmp/scout-mail-names.env
   cat /tmp/scout-directory.ndjson /tmp/scout-mail-names.env
   ```

   The image of the app does not hold `ops/cloudflare/`. So the next step runs on the Mac.
2. Copy the two files to the Mac with the same names (for example, copy the text from the terminal).
   Then, in the Worker folder on the Mac:

   ```sh
   python3 -I sync-addresses.py build --env /tmp/scout-mail-names.env --directory /tmp/scout-directory.ndjson
   ```

3. The last line of the output is a JSON array, for example
   `["abuse@scoutguide.net","alerts@scoutguide.net",...]`. It must have 7 addresses.
   If the script prints `DIFFERENCE` or `ERROR`, stop. Tell the lead agent. Do not set the secret.
4. Delete `/tmp/scout-directory.ndjson` and `/tmp/scout-mail-names.env` on both computers.
5. On the Mac, set the secret. Paste the JSON array when wrangler asks for the value:

   ```sh
   npx --yes wrangler@4.156.0 secret put VALID_ADDRESSES
   ```

A later `wrangler deploy` keeps the secret.

## 6. Set the backup address (BACKUP_ADDRESS)

1. In the dashboard, open **scoutguide.net > Email > Email Routing > Destination addresses**.
   Add the backup address. Confirm the verification message.
2. On the Mac:

   ```sh
   npx --yes wrangler@4.156.0 secret put BACKUP_ADDRESS
   ```

   Type the backup address when wrangler asks for the value.

## 7. Routing rules for the tests

Do stage 1 of `scout/ops/cloudflare/routing-rules.md`. Also add these test rules. Each one goes to the Worker `scout-mail-edge`:

| Custom address | Use |
|---|---|
| `dmarc@scoutguide.net` | Known address (an alias of the owner account). |
| `m2-unknown@scoutguide.net` | Unknown address. The Worker must reject it. |

In **Email Routing > Settings**, turn on **Subaddressing**, if the setting exists. Without it, a rule for
`dmarc@` may not match `dmarc+tag@`.

## 8. Tests

Record each result in section 10. For each check of an object in R2, use the dashboard
(**R2 > scout-mail-inbound > Objects**) or this command:

```sh
npx --yes wrangler@4.156.0 r2 object get "scout-mail-inbound/<key>" --remote --file /tmp/m2.eml
```

Read the Worker log in **Workers & Pages > scout-mail-edge > Logs**.

### 8.1 Unknown address (M2 check)

1. From Gmail, send a short message to `m2-unknown@scoutguide.net`.
2. Pass: Gmail shows a bounce with a 5xx error and the text "No such user". No new object is in R2.
3. Record the exact error line of the bounce.

### 8.2 Known address and the time to R2 (M2 check)

The ingest job (M3) does not exist yet. So the home server takes no part. This is the "home server off" case.

1. Note the time. From Gmail, send a short message to `dmarc@scoutguide.net`.
2. Pass: a new object `inbound/...eml` is in R2. Its metadata `received-at` is 10 seconds or less after Gmail sent the message
   (read the `Date` header in the object).
3. Open the object. It is the full raw message with the Cloudflare `Authentication-Results` header.

### 8.3 `+tag` (M2 check)

1. From Gmail, send a message to `dmarc+m2test@scoutguide.net`.
2. Pass: the object metadata `rcpt-to` is `dmarc+m2test@scoutguide.net`.

### 8.4 Null sender (M2 check)

The unit tests prove the rule. A live null sender comes from a bounce. Do this check after M4:
send a message from `dmarc@scoutguide.net` through the relay to a non-existent Gmail address.
Pass: the bounce object in R2 has the metadata `mail-from` = `<>`.

### 8.5 T2 size test (on Workers Paid)

Send messages with a raw size of about 1, 10, 20 and 24 MiB to `dmarc@scoutguide.net`.
Gmail limits a message to about 25 MB with the attachment encoding. For 20 and 24 MiB, use a sender with a
larger limit, or the relay after M4. Email Routing accepts up to 25 MiB.

1. Make one test file for each size, and keep its SHA-256:

   ```sh
   for n in 1 7 14 17; do head -c $((n * 1024 * 1024)) /dev/urandom > "/tmp/t2-$n.bin"; shasum -a 256 "/tmp/t2-$n.bin"; done
   ```

   Base64 makes the raw size about 4/3 of the file: 7 MiB gives about 10 MiB, 14 about 20, 17 about 24.
2. Send each file as an attachment.
3. For each object: `raw-size` equals the object size. Get the object. Compare the attachment SHA-256:

   ```sh
   python3 -I -c 'import email, hashlib, sys
   from email import policy
   m = email.message_from_binary_file(open(sys.argv[1], "rb"), policy=policy.default)
   for p in m.iter_attachments(): print(p.get_filename(), hashlib.sha256(p.get_content()).hexdigest())' /tmp/m2.eml
   ```

4. Pass: each SHA-256 equals the SHA-256 of step 1. The Worker log has no `EXCEEDED_CPU` and no `store-failed`.

### 8.6 T3 throw and forward test

Deploy the two test Workers. Then add two test routing rules.

```sh
npx --yes wrangler@4.156.0 deploy -c t3/wrangler-t3a.toml
npx --yes wrangler@4.156.0 deploy -c t3/wrangler-t3b.toml
npx --yes wrangler@4.156.0 secret put VALID_ADDRESSES -c t3/wrangler-t3b.toml   # value: ["m2-t3b@scoutguide.net"]
npx --yes wrangler@4.156.0 secret put BACKUP_ADDRESS -c t3/wrangler-t3b.toml    # value: the backup address
```

| Custom address | Worker |
|---|---|
| `m2-t3a@scoutguide.net` | `scout-mail-t3a` |
| `m2-t3b@scoutguide.net` | `scout-mail-t3b` |

(a) From Gmail, send one message to `m2-t3a@scoutguide.net`. Wait one hour. Record what Gmail shows:
a delay notice (temporary error, retry), a bounce (permanent error) or nothing.

(b) From Gmail, send one message with a 1 MB attachment to `m2-t3b@scoutguide.net`. The test bucket reads
64 KiB and then fails. Pass: the backup address gets the full message, and the attachment opens.

For (b), also read the log of `scout-mail-t3b` (**Workers & Pages > scout-mail-t3b > Logs**) and record the
outcome in section 10. Record one of these values:

- `forwarded`: the lines `store-failed` and `forwarded` are in the log. The forward step ran.
- `forward-failed`: the lines `store-failed` and `forward-failed` are in the log. The forward step ran and failed.
- `store-failed` only: the Worker stopped after the failed write. Tell the lead agent.
- No line: the Worker did not complete (a hang or a limit). This is not the same as "the forward does not work". Tell the lead agent.

Also record if the line `pipe-stop-timeout` is in the log. It shows that the aborted pipe gave no result
in 2 seconds and that the Worker continued to the forward step.

After the test, delete the two test rules and the two test Workers:

```sh
npx --yes wrangler@4.156.0 delete -c t3/wrangler-t3a.toml
npx --yes wrangler@4.156.0 delete -c t3/wrangler-t3b.toml
```

Rules for the result (subsystem-mail.md section 5.5):

- (a) changes nothing in the design. If the sender gets no error and no bounce, the forward step is mandatory. It is in the Worker.
- (b) If the backup address does not get the full message, tell the lead agent. The forward path must then
  change. `message.forward()` takes no body, so `message.raw.tee()` alone cannot fix it.

### 8.7 Clean up

Delete the rule for `m2-unknown@`. Keep the rule for `dmarc@` until M11. Delete each test object from R2,
or let the 30-day lifecycle rule delete them. The ingest job (M3) delivers each object that stays in the bucket.

## 9. Add an address later

1. Add the account or the alias to Stalwart through the M1 plan (`scout/ops/mail/stalwart/plan.ndjson.tmpl`).
2. Add the same address to `addresses.txt`. CI (`check-mail-addresses.sh`) fails until both lists are equal.
3. Deploy the M1 change (`apply-config.sh`). Then do section 5 again.

Note: `mailtest@` (section 11.4 of the plan) is not in the M1 plan. To use it, add it with step 1 and step 2 first.

## 10. Results

| Test | Date | Result | Notes |
|---|---|---|---|
| 8.1 unknown address, 5xx with "No such user" | | | Bounce line: |
| 8.2 known address in R2 within 10 seconds | | | Seconds: |
| 8.3 `+tag` kept in `rcpt-to` | | | |
| 8.4 null sender is `<>` (after M4) | | | |
| 8.5 T2 1 MiB | | | SHA-256 equal: |
| 8.5 T2 10 MiB | | | SHA-256 equal: |
| 8.5 T2 20 MiB | | | SHA-256 equal: |
| 8.5 T2 24 MiB | | | SHA-256 equal: |
| 8.6 T3 (a) what the sender sees after a throw | | | |
| 8.6 T3 (b) forward after a partial read | | | Log outcome (`forwarded`, `forward-failed`, `store-failed` only, or no line): . `pipe-stop-timeout` line (yes or no): |
