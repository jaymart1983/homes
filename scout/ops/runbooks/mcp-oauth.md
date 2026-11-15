# Runbook: MCP OAuth server, full (work package MCP-01)

This runbook is for the owner. Do these steps after the deploy of the code with MCP-01 (runbook `deploy.md`).
The deploy applies migration `0230_mcp01_oauth_full.sql`. Time: about 30 minutes.

The steps test the parts that need the real apps, the phones and Cloudflare. The automated tests cover the server rules on the build computer (`scout/tests/app/test_mcp01_oauth_db.py`).

## What MCP-01 adds

1. Each approval on the consent page needs the password and a new TOTP code. A TOTP code works for one approval only. For a second approval, wait for the next code.
2. Admin, then the Profile tab, "Connected AI apps": each person sees the connected AI apps and can revoke them. Revoke removes each token of that app for that person.
3. Admin part of the same page:
   - Make a manual Gemini client. The page shows the client secret one time only.
   - Open a new bind window for a Gemini client.
   - Disable or enable a client.
   - Open or close the `/register` window (10 minutes or less, one app).
4. A used authorization code that comes back revokes the tokens of its grant.
5. Rate limits: `/authorize` (5 failed approvals in 15 minutes for each user name and each address), `/token` (20 failures in 15 minutes for each pair of client and address, 100 for each address), `/register` (5 failures in 15 minutes for each address).

## Step 1. Cloudflare rate-limit rule (PLAN.md section 7.1)

1. Open the Cloudflare dashboard. Select the zone `scoutguide.net`.
2. Go to Security, then WAF, then "Rate limiting rules". Select "Create rule".
3. Name: `scout-auth`.
4. Expression: `(http.host eq "app.scoutguide.net" and (http.request.uri.path in {"/api/auth/login" "/authorize" "/token" "/register"}))`.
5. Rate: 60 requests in 1 minute for each IP. Action: Block for 10 minutes.
6. Save the rule.

Do not use a lower rate. Claude and Gemini send the token requests of all users from a few addresses.

## Step 2. Claude: connect, read-only grant, revoke

1. On a computer, open claude.ai. Go to Settings, then Connectors.
2. If a Scout connector exists from MCP-00, keep it. Else add the custom connector with the URL `https://app.scoutguide.net/mcp`.
3. Select Connect (or Disconnect, then Connect). The Scout consent page opens.
4. Check that the page shows "App: Claude" and the full redirect URI `https://claude.ai/api/mcp/auth_callback`.
5. Clear the box "Send summaries and corrections". Type your user name, the password and a TOTP code. Select Approve.
6. In the Scout app, open Admin, then the Profile tab. Find "Connected AI apps".
7. Check that Claude shows the badge "Read only" and the scope "Read Scout data" only.
8. In Claude, ask: "Use Scout. Call get_overview." Check that the answer shows the counts.
9. In the Scout app, select Revoke for Claude, then "Revoke now". The page says "2 token(s) removed" or more.
10. In Claude, ask the same question again. Expected: Claude cannot call Scout, or Claude asks you to connect again.
11. Connect Claude again (items 3 to 5). Keep the box "Send summaries" selected this time.
12. Make a test of the TOTP rule: start a second connection at once (Disconnect, then Connect) and type the same TOTP code again. Expected: the page refuses the code. Wait for the next code. Then the approval works.

## Step 3. Gemini: manual client from the Profile tab

1. In the Scout app (admin account), open Admin, then the Profile tab. Find "OAuth Clients".
2. Select "Add". Type the name (for example the name of the person). Keep "Redirect URI" empty. Select "Add".
3. The dialog shows the client ID and the client secret one time. Show them to the person on the screen or write them on paper. Do not send them by mail or chat. Select "Done".
4. The person adds the custom app in Gemini (MCP-00 runbook `docs/rebuild/research/mcp-spike.md`, section 6, step 7, items 2 to 4) inside the 15 minutes.
5. On the consent page, check "First use of this client" and a redirect URI that starts with `https://oauth-redirect.googleusercontent.com/`. Approve with the password and a TOTP code.
6. In the Gemini app, type: "@Scout give me the Scout overview." The answer shows the counts. This proves that the Gemini token request with the encrypted secret passes.
7. The person opens Admin, then the Profile tab in the Scout app. Gemini shows in "Connected AI apps".
8. After one hour or more, ask Gemini again. The answer still works. This proves the refresh with no rotation for Google.

If the first connection did not happen in the 15 minutes, the client shows "Not bound". Open the "⋮" menu of the client and select "Open for 15 minutes". Then do items 4 to 6 again.

## Step 3b. OAuth clients: add, reset the secret, rename, delete (work package OAUTH-UI)

The admin does these steps in the Scout app: Admin, then the Profile tab, then "OAuth Clients". The old address `/settings/ai` opens the same tab.

1. **Add.** Select "Add". Type a name. The redirect URI is optional:
   - Empty: the first Google Gemini redirect URI that connects in the next 15 minutes is bound to the client.
   - With a URI: a custom client with a secret. Only this exact URI works (https, or http on localhost for a local test).
2. The dialog shows the client ID and the client secret with a copy button for each. Scout shows the secret one time only. Select "Done".
3. Each row shows the client name and the client ID. The "⋮" menu of a row has "Reset secret", "Rename" and "Delete".
4. **Reset secret.** Confirm the dialog. The old secret stops at once. Each token and each open code of the client is revoked. The dialog shows the new secret one time. Each person must type the new secret in the app and connect it again.
5. **Rename.** The name is display text only. It changes no secret and no token.
6. **Delete.** Confirm the dialog. Scout removes each token and each code of the client and erases its secret. The client leaves the list and cannot authenticate. The audit rows in `ops.mcp_call` stay (the row in `auth.oauth_client` stays hidden with `deleted_at`).
7. Claude (published identity, CIMD) has no secret, so it has no "Reset secret". A delete of Claude removes each Claude token. The client comes back as a new row when a person connects Claude again.
8. A public client (no secret) comes only from the command `add-client --public` or the API field `kind: "public"`.

The same steps as commands in the app container:

```
python -m scout.auth.oauth_admin reset-secret CLIENT_ID
python -m scout.auth.oauth_admin delete CLIENT_ID
```

## Step 3c. TOTP: delete and set up again (work package OAUTH-UI)

Each person has one authenticator app at a time.

1. Open Admin, then the Profile tab. "Authenticator (TOTP)" shows the status "Enabled".
2. Select "Delete TOTP". Type the current password and a current TOTP code. Select "Delete TOTP".
3. Scout removes the TOTP secret and the recovery codes. The other sessions of the person end.
4. The section shows "Set up authenticator app". Type the password, scan the QR code and type one code. Save the new recovery codes.
5. Until step 4 is done, the person cannot approve an AI app (the consent page needs a TOTP code), and the next login starts with the setup.

## Step 4. Optional: client registration with an approval (work package OAUTH-UI)

Use this only for an app that cannot use CIMD or a manual client, for example the MCP Inspector with automatic registration.

1. In the Scout app (admin account), open Admin. The Settings tab opens. Find "Client registration".
2. Turn the switch on. `/register` accepts one app. The switch turns off by itself after 15 minutes if no app registers.
3. Connect the app. It registers itself. The app gets a normal registration answer, but its client is pending.
   Each admin gets a push message "An app asks to register" (if push is on).
4. Approve or deny the pending client in one of two places:
   - Admin, Settings tab, "Client registration", list "Pending": select "Approve" or "Deny".
   - The consent page that the app opens: the page shows the app name, the redirect URI and the note "New app".
     An admin who approves with the password and a TOTP code also approves the client.
     A person who is no admin gets an error page.
5. Approve makes the client active and turns the registration off. Deny deletes the pending client and turns the registration off.
6. Only one pending client exists at a time. A second registration gets an error until the admin approves or denies the first one.
7. The active client shows in Admin, Profile tab, "OAuth Clients".

The same steps as commands in the app container:

```
python -m scout.auth.oauth_admin open-register --minutes 15 --clients 1
python -m scout.auth.oauth_admin list        # the pending client shows the state "pending"
python -m scout.auth.oauth_admin approve
python -m scout.auth.oauth_admin deny
python -m scout.auth.oauth_admin close-register
```

Each register, approve, deny and switch change writes a log line that starts with "OAuth registration audit".
`/register` refuses an address for 15 minutes after 5 failed registrations.

## Step 5. Records

| Item | Date | Result | Note |
|---|---|---|---|
| Step 1: Cloudflare rule `scout-auth` | | | |
| Step 2: read-only grant shows "Read only" | | | |
| Step 2: revoke removes the Claude tokens | | | |
| Step 2: the same TOTP code is refused for a second approval | | | |
| Step 3: Gemini client from the Profile tab, `@Scout` call passes | | | |
| Step 3: Gemini still works after one hour (no rotation) | | | |
| Step 4: /register window (optional) | | | |

## Troubleshooting

1. **"Each approval needs a new TOTP code."** You used this code for an approval a moment ago. Wait for the next code (30 seconds or less).
2. **"Too many failed attempts."** Wait 15 minutes. The limit counts failed approvals for each user name and each address.
3. **Claude or Gemini stops after a revoke.** This is the expected result. Connect the app again.
4. **The admin disabled the Claude client by mistake.** Open the "⋮" menu of the Claude row and select "Enable". Each person must connect Claude again.
5. **A 429 from Cloudflare on `/token`.** The Cloudflare rule is too strict. Raise the rate in step 1.
6. **A client secret is lost.** Scout cannot show a secret again. Use "Reset secret" in the "⋮" menu of the client (step 3b) and type the new secret in the app.
