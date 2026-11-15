# Runbook: MCP OAuth server, full (work package MCP-01)

This runbook is for the owner. Do these steps after the deploy of the code with MCP-01 (runbook `deploy.md`).
The deploy applies migration `0230_mcp01_oauth_full.sql`. Time: about 30 minutes.

The steps test the parts that need the real apps, the phones and Cloudflare. The automated tests cover the server rules on the build computer (`scout/tests/app/test_mcp01_oauth_db.py`).

## What MCP-01 adds

1. Each approval on the consent page needs the password and a new TOTP code. A TOTP code works for one approval only. For a second approval, wait for the next code.
2. Settings, then "AI connections": each person sees the connected AI apps and can revoke them. Revoke removes each token of that app for that person.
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
6. In the Scout app, open Settings, then "AI connections".
7. Check that Claude shows the badge "Read only" and the scope "Read Scout data" only.
8. In Claude, ask: "Use Scout. Call get_overview." Check that the answer shows the counts.
9. In the Scout app, select Revoke for Claude, then "Revoke now". The page says "2 token(s) removed" or more.
10. In Claude, ask the same question again. Expected: Claude cannot call Scout, or Claude asks you to connect again.
11. Connect Claude again (items 3 to 5). Keep the box "Send summaries" selected this time.
12. Make a test of the TOTP rule: start a second connection at once (Disconnect, then Connect) and type the same TOTP code again. Expected: the page refuses the code. Wait for the next code. Then the approval works.

## Step 3. Gemini: manual client from Settings

1. In the Scout app (admin account), open Settings, then "AI connections".
2. In "Add a Gemini client", type the label (for example the name of the person). Keep 15 minutes. Select "Make the Gemini client".
3. The page shows the client ID and the client secret. Show them to the person on the screen or write them on paper. Do not send them by mail or chat. Select "I saved the values".
4. The person adds the custom app in Gemini (MCP-00 runbook `docs/rebuild/research/mcp-spike.md`, section 6, step 7, items 2 to 4) inside the 15 minutes.
5. On the consent page, check "First use of this client" and a redirect URI that starts with `https://oauth-redirect.googleusercontent.com/`. Approve with the password and a TOTP code.
6. In the Gemini app, type: "@Scout give me the Scout overview." The answer shows the counts. This proves that the Gemini token request with the encrypted secret passes.
7. The person opens Settings, then "AI connections" in the Scout app. Gemini shows with the redirect URI.
8. After one hour or more, ask Gemini again. The answer still works. This proves the refresh with no rotation for Google.

If the first connection did not happen in the 15 minutes, select "New bind window" for that client and do items 4 to 6 again.

## Step 4. Optional: the /register window

Use this only for an app that cannot use CIMD or a manual client, for example the MCP Inspector with automatic registration.

1. In "Client registration window", keep 10 minutes and select "Open for one app".
2. Connect the app. It registers itself. The window closes after the first registration.
3. Check that the new client shows the badge "Registered in a /register window" and the kind from its redirect URI.
4. If the app did not register, select "Close now".

## Step 5. Records

| Item | Date | Result | Note |
|---|---|---|---|
| Step 1: Cloudflare rule `scout-auth` | | | |
| Step 2: read-only grant shows "Read only" | | | |
| Step 2: revoke removes the Claude tokens | | | |
| Step 2: the same TOTP code is refused for a second approval | | | |
| Step 3: Gemini client from Settings, `@Scout` call passes | | | |
| Step 3: Gemini still works after one hour (no rotation) | | | |
| Step 4: /register window (optional) | | | |

## Troubleshooting

1. **"Each approval needs a new TOTP code."** You used this code for an approval a moment ago. Wait for the next code (30 seconds or less).
2. **"Too many failed attempts."** Wait 15 minutes. The limit counts failed approvals for each user name and each address.
3. **Claude or Gemini stops after a revoke.** This is the expected result. Connect the app again.
4. **The admin disabled the Claude client by mistake.** Select Enable on the Claude row. Each person must connect Claude again.
5. **A 429 from Cloudflare on `/token`.** The Cloudflare rule is too strict. Raise the rate in step 1.
