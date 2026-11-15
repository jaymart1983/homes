# Runbook: connect the mail API to Stalwart (work package M5a)

The owner runs these steps on the Unraid host. An agent never runs them.
After these steps, the `app` container reads the mailbox of each user through JMAP.
The read screens come in M5b. Until then, you can see the API answers as JSON in the browser.

Design: `docs/rebuild/design/subsystem-mail.md`, sections 9.2 and 13 (M5a).

## 0. Before you start

Check each item:

1. The M1 runbook (`mail.md`) is done. Step 7 of its section 5 (JMAP from the app address) passed.
2. The key file of the app container exists:

   ```sh
   ls -l /mnt/user/appdata/scout/secrets/mail_jmap_app
   ```

   `apply-config.sh` writes this file. The keys in it work only from the app address `172.30.240.3`.
3. The deployed release has migration `0730_m5a_mail_accounts.sql`. `deploy.sh` applies it.
4. You know the Scout user names of the two people. `./dc.sh exec -T app python -m scout.auth.cli --help` lists the user commands.

## 1. Import the keys

The command reads the key file from standard input. It does these steps:

1. It checks that the file has a key and an account ID for `owner`, `wife`, `alerts` and `scout`.
2. It calls Stalwart one time with each key. It stops and changes nothing if a key does not work.
3. It writes each key, encrypted, into the secret store (`auth.secret`). It writes one row for each account into `ops.mail_accounts`.

The command never prints a key. Run it:

```sh
cd /mnt/user/appdata/scout/ops
./dc.sh exec -T app python -m scout.mail.cli import-keys \
  --user owner=<owner user name> --user wife=<wife user name> \
  < /mnt/user/appdata/scout/secrets/mail_jmap_app
```

The last line must be `Done. The mail API uses the new keys at the next request.`

Show the result:

```sh
./dc.sh exec -T app python -m scout.mail.cli status
```

Each of the four lines must show `key=stored` and `auth_failed_at=-`.

## 2. Checks on the real server

Do these checks after the import. Sign in to `https://app.scoutguide.net` as each person in turn.
Open each address in the same browser. The browser shows JSON.

1. **Own Inbox with correct counts.** Open `https://app.scoutguide.net/api/mail/mailboxes`.
   - `own.address` is the address of the person who is signed in.
   - The `inbox` row has `unread_emails` and `total_emails`. Compare them with the Stalwart WebUI on the home network.
2. **No access to the mail of the other person.** Open `https://app.scoutguide.net/api/mail/threads`.
   Copy one `thread_id`. Sign in as the other person. Open `https://app.scoutguide.net/api/mail/threads/<thread_id>`.
   The answer must be 404, or a thread of the person who is now signed in. Never the thread of the first person.
3. **Shared alerts Inbox, read-only.** As each person, open `https://app.scoutguide.net/api/mail/threads?account=alerts`.
   The answer lists the alert mail. `scout/ops/ci/mail-api-live.sh` checks in CI that each change on it gets 403.
4. **Search in 2 seconds or less.** Send a test message with a unique word to your address. Wait one minute.
   Open `https://app.scoutguide.net/api/mail/threads?q=<word>`. The thread must be in the list.
   The browser network panel must show 2 seconds or less for the request.
5. **No key in a log.** Run:

   ```sh
   KEYS="$(sed -n 's/^MAIL_JMAP_KEY_[A-Z]*=//p' /mnt/user/appdata/scout/secrets/mail_jmap_app)"
   ./dc.sh logs --no-color app 2>&1 | grep -cF "$KEYS"
   unset KEYS
   ```

   The count must be `0`.

Write the results in `docs/rebuild/research/mail-tests.md` under "M5a".

## 3. Errors

| Answer | Cause | Action |
|---|---|---|
| 404 "No mail account is linked to this user." | The user is not in `--user` of the import. | Run step 1 again with the correct user names. |
| 502 "The mail server refused the app key." | Stalwart refused the key. The row gets `auth_failed_at`. | Make new keys (section 6 of `mail.md`). Then run step 1 again. |
| 503 "The mail server is not available." | Stalwart is stopped or slow. | `./dc.sh ps mail` and `./dc.sh logs --tail 100 mail`. |
| 503 "The mail key cannot be read." | The secret store key changed after the import. | Run step 1 again. |

## 4. Later changes

- New keys from `apply-config.sh`: run step 1 again. The push state of an unchanged account stays.
- A different JMAP address: set `SCOUT_MAIL_JMAP_URL` in `app.env`. The address must be a private IP address. The default is `http://172.30.240.2:8080/jmap/`.

## 5. Undo

Remove the rows and the keys. The mail API then answers 404 for each user.
`<su>` is the value of `POSTGRES_USER` in `db.env`.

```sh
cd /mnt/user/appdata/scout/ops
./dc.sh exec -T db psql -U <su> -d scoutguide \
  -c "DELETE FROM ops.mail_accounts" -c "DELETE FROM auth.secret WHERE key LIKE 'mail.jmap.app.%'"
```
