# Runbook: make the Scout user `agent` (work package AG-4a, owner action 5.2)

The owner runs these steps on the Unraid host. An agent never runs them.

The cloud agents connect to `https://app.scoutguide.net/mcp/agent` as the Scout user `agent`.
This user has the role `agent`:

- It can approve a grant only for `/mcp/agent`. It cannot approve a grant for `/mcp`.
- Its token works only on `/mcp/agent`. The same token on `/mcp` gets 403.
- It cannot sign in to the Scout web app. Thus it cannot enroll TOTP on the web page.
  The command below enrolls TOTP in the terminal.
- A token of the owner or of his wife on `/mcp/agent` gets 403.

## 0. Before you start

1. The release has work package AG-4a. Check that the agent metadata document answers:

   ```sh
   curl -s https://app.scoutguide.net/.well-known/oauth-protected-resource/mcp/agent
   ```

   The result must show `"resource":"https://app.scoutguide.net/mcp/agent"`.
2. Check that the endpoint asks for a token and gives no redirect:

   ```sh
   curl -sI -X POST https://app.scoutguide.net/mcp/agent
   ```

   The result must show `401` and a `WWW-Authenticate` header with
   `resource_metadata="https://app.scoutguide.net/.well-known/oauth-protected-resource/mcp/agent"`.
   It must not show a `location` header.
3. Have an authenticator app ready on your phone. Use an entry that is not the entry of your own user.

## 1. Make the user

```sh
cd /mnt/user/appdata/scout/ops
docker exec -it scoutv2-app-1 python -m scout.auth.cli create-user agent "Scout agent" agent
```

1. Type a new long password two times. The command does not show it.
   Keep the password in your password manager as "Scout agent".
2. The command shows one `otpauth://totp/...` line one time only.
   Add it to the authenticator app (manual entry, or make a QR code from it on your own computer).
3. Do not paste the line in a chat, a ticket or a commit. Clear the terminal after this step.

## 2. Test the sign-in (with action 5.3 in work package AG-8)

1. In claude.ai, add the custom connector `https://app.scoutguide.net/mcp/agent` with the name "Scout Agent".
2. The Scout consent page shows "Scout endpoint: Scout Agent". It offers no mailbox box.
3. Sign in with the user name `agent`, the agent password and the agent TOTP code.
4. A sign-in with your own user on this page fails. This is correct.

## 3. New TOTP key or a lost phone

```sh
docker exec -it scoutv2-app-1 python -m scout.auth.cli agent-totp agent
```

The command shows a new `otpauth://` line and ends each OAuth grant of the `agent` user.
Connect "Scout Agent" in claude.ai again (step 2).

## 4. Stop the agent user

To stop all agent access at once, disable the user:

```sh
./dc.sh exec -T db psql -X -U scout -d scoutguide \
  -c "update auth.app_user set disabled_at = now() where username = 'agent'"
```

Each token of the user then gets 401 at the next call.
