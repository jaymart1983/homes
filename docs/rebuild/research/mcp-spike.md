# MCP-00: OAuth spike with real apps

Work package MCP-00 (PLAN.md section 13.4). Date: 2026-11-14. Model: Opus.

Status: the server part is built and tested on the build computer. The real-app part needs the deploy. The owner runs section 6 after the deploy and writes the results in section 7.

## 1. Summary

- Scout is its own OAuth 2.1 authorization server. The MCP endpoint `/mcp` is the protected resource.
- Claude connects with its Client ID Metadata Document (CIMD), token method `none`. Scout does not fetch the document. Scout keeps a pinned copy in an allowlist.
- Gemini connects with a manual client (client ID and client secret). The owner makes the client with one command. The secret is stored encrypted.
- `/register` is closed. It always gives 403. The metadata lists no registration endpoint.
- The spike has one tool: `get_overview`. MCP-02 adds the other read tools.
- The official MCP Python SDK client completed the full OAuth flow against Scout in a local test (discovery from the 401, CIMD, consent, PKCE, `iss`, token, tool call).

## 2. Files

| File | Content |
|---|---|
| `scout/scout/auth/oauth_config.py` | Lifetimes, scopes, the CIMD allowlist (Claude), the Google redirect rule, redirect URI rules |
| `scout/scout/auth/oauth_store.py` | Clients, codes and tokens in the schema `auth`. Hashes only. Secret check. Refresh rotation and reuse detection |
| `scout/scout/auth/oauth_routes.py` | The two well-known documents, `/authorize` (GET and POST), `/token`, `/register` (closed) |
| `scout/scout/auth/oauth_page.py` | The consent page, the error page and the return page (server HTML, no script) |
| `scout/scout/auth/oauth_admin.py` | Owner commands: `add-gemini`, `add-client`, `rebind`, `list`, `disable` |
| `scout/scout/mcp/server.py` | The `/mcp` endpoint: token check, host check, the SDK Streamable HTTP handler, the tool `get_overview` |
| `scout/db/migrations/0200_mcp00_oauth_bind.sql` | Two columns on `auth.oauth_client` for the one-time bind of the Gemini redirect URI |
| `scout/scout/api/app.py` (shared) | Includes the OAuth router and the `/mcp` route. The lifespan runs the MCP session manager |
| `scout/pyproject.toml`, `scout/uv.lock` (shared) | `mcp==2.3.0` (released 2026-10-02) |
| `scout/tests/app/test_mcp00_unit.py` | Tests with no database |
| `scout/tests/app/test_mcp00_oauth_db.py` | Claude and Gemini flows with raw HTTP against a real database |
| `scout/tests/app/test_mcp00_sdk_client.py` | The official SDK client runs the full flow |
| `scout/tests/app/test_security_unit.py` (shared) | The public route list now names the OAuth routes |

## 3. Design decisions

1. **Own routes, SDK transport.** Scout uses the SDK only for the MCP protocol (`MCPServer`, stateless Streamable HTTP, JSON responses). Scout writes the OAuth routes. Reasons:
   - The SDK has no server-side CIMD.
   - The SDK client authenticator compares a plain stored secret. Scout decrypts the secret and compares in constant time.
   - The consent step must ask for the password and TOTP on each approval and must send `iss`.
2. **Exact route `/mcp`.** The route is not a mount. `curl -sI /mcp` gives 401 with no redirect. A request to `/mcp/` gets a 307 to `/mcp` on the same host. Type the URL with no trailing slash.
3. **Pinned CIMD.** The Claude document was read on 2026-11-14: one redirect URI `https://claude.ai/api/mcp/auth_callback`, token method `none`. If Anthropic changes it, the consent step shows an error page with the redirect URI that Claude sent. Then update `CLAUDE_CIMD` in `oauth_config.py`.
4. **Gemini redirect bind.** The Google redirect URI holds the Google user ID. The owner does not know it in advance. `add-gemini` opens a bind window (default 10 minutes). The first approved request in the window stores its exact redirect URI. The URI must start with `https://oauth-redirect.googleusercontent.com/r/` or `/a/`. After the bind, only an exact match works. `rebind` opens a new window and revokes the old tokens.
5. **One manual client for each Gemini account.** Each person who uses Gemini gets a separate client, because each Google account has a different redirect URI.
6. **Return page, not a 302.** The CSP rule `form-action 'self'` blocks a redirect to another origin after a form post. The approval answer is a page with a meta refresh and a link. A browser test on the build computer confirmed the navigation to the redirect URI.
7. **Scopes.** `scout:read` is always granted. `scout:write` is a checkbox (set when the client asks for it). `mail:read` is a checkbox that is never preselected. Unchecked write gives a read-only grant. `offline_access` is ignored. Each grant gets a refresh token.
8. **Refresh.** Claude (and each non-Google client) rotates the refresh token. A rotated token that comes back revokes each token of that user and that client. A Google client keeps its refresh token (no rotation). The response then has no `refresh_token`.
9. **Hashes only.** Codes, access tokens and refresh tokens are stored as HMAC-SHA256 hashes with the session key. Each value has a prefix (`sgac_`, `sgat_`, `sgrt_`, `sgcs_`) for secret scanners.
10. **Resource.** A token is valid only for `https://app.scoutguide.net/mcp`. If the client sends no `resource`, Scout uses that URL.
11. **Host check.** The SDK host check permits only the host of `SCOUT_PUBLIC_ORIGIN`. Another host gets 421.
12. **CORS.** Only the metadata documents and `/token` send `Access-Control-Allow-Origin: *`, for browser clients such as the MCP Inspector. These routes use no cookie. `/authorize` and `/mcp` send no CORS header.
14. **Popup opener.** Each other route sends `Cross-Origin-Opener-Policy: same-origin`. The pages of `/authorize` (consent, error and return page) send `unsafe-none`. Claude or Gemini on the web can open the consent step in a popup. The client callback page then needs `window.opener` to report the result. `frame-ancestors 'none'` and `X-Frame-Options: DENY` stay on these pages. No test with a real client confirmed the popup behavior yet (step 6 and step 7).
13. **Audit.** Each `get_overview` call writes one `ops.mcp_call` row with the user, the client and `client_kind`. The row holds no argument text.

## 4. Local test results (2026-11-14, build computer)

| Test | Result |
|---|---|
| `scout/ops/ci/python.sh` (lint, format, unit tests, E-2) | Pass |
| `CI_TAG=mcp-00-app APP_DB_PORT=55602 scout/ops/ci/app-db-tests.sh` (all app database tests, MCP-00 included) | Pass, 197 tests |
| `CI_TAG=mcp-00-mig scout/ops/ci/migrations.sh` | All 16 migrations applied. The migration rule holds. The later step `ch0_scouting_plan.sql` (package CH-0, in progress in the same worktree) failed. It is not an MCP-00 file. |
| `scout/ops/ci/migrations.sh --self-test` | Pass |
| Migration 0200 down and up again, and its check constraints | Pass (manual script) |
| `scout/ops/ci/audit.sh` | Pass. pip-audit: no known vulnerabilities |
| gitleaks, directory scan of the MCP-00 folders | No leaks |
| `docker build --target app` and `no-browser.sh image` | Pass. The image imports `scout.mcp.server` |
| Live server on `http://localhost:55601`: `curl -sI /mcp` | `401`, `www-authenticate: Bearer resource_metadata="http://localhost:55601/.well-known/oauth-protected-resource/mcp", scope="scout:read scout:write"`. No redirect. |
| Live server: both well-known documents | 200 with the expected values. No `registration_endpoint`. |
| Live server: `POST /register` | 403 `access_denied` |
| Browser: consent page at 375 pixels | Readable. Shows the client name, the kind and the full redirect URI |
| Browser: Deny on a local test client | The browser went to the redirect URI with `error=access_denied`, `state` and `iss` |
| SDK client full flow (`test_mcp00_sdk_client.py`) | Pass: 401, metadata, CIMD client ID, consent with password and TOTP, `iss` check, PKCE, token, `initialize`, `tools/list`, `get_overview` |

The database tests also prove these rules:

- Each approval needs the password and a TOTP code. A missing code, a wrong password or a wrong code gives no code.
- An unknown client, a URL client ID outside the allowlist, or an unregistered redirect URI gives an error page with no redirect.
- `plain` PKCE, no PKCE, a wrong response type, an unknown scope and a wrong resource give an error redirect with `iss`.
- A code works one time. A wrong verifier uses the code. An expired code fails.
- Read-only grant, the `mail:read` option, Claude rotation and reuse detection, Google no-rotation, expired refresh token (`invalid_grant`).
- Gemini: no secret and a wrong secret give `invalid_client` (401). The secret works with `client_secret_post` and `client_secret_basic`. The secret is not in the table as plain text.
- The bind refuses a non-Google URI and a closed window. After the bind, a second Google URI is refused.
- An `agent` token gets 403. An agent user cannot approve. A token for `/mcp/agent` gets 401 on `/mcp`. A wrong `Host` gets 421. A disabled client stops its tokens.
- The sixth failed approval in 15 minutes gets 429, also with the right password and code.

## 5. Acceptance checks of MCP-00

| Check | Status | Note |
|---|---|---|
| `curl -sI https://app.scoutguide.net/mcp` gives 401 with `WWW-Authenticate` and `resource_metadata`, no redirect | Pass on a local server. Not run on the public URL | Section 6, step 3 |
| Both well-known documents served | Pass on a local server. Not run on the public URL | Section 6, step 3 |
| MCP Inspector completes the flow | Not run. The SDK client test passed in its place | Section 6, step 5 |
| The owner's Claude Android app calls `get_overview` | Not run (needs the deploy and the phone) | Section 6, step 6 |
| The wife's Gemini iPhone app calls `get_overview` with `@Scout` | Not run (needs the deploy and the phone) | Section 6, step 7 |
| CIMD works for Claude | Pass with the SDK client and the pinned Claude client ID. Not run with claude.ai | Section 6, step 6 |
| A manual client works for Gemini | Pass with raw HTTP and a Google-form redirect URI. Not run with Gemini | Section 6, step 7 |
| `/register` is closed | Pass | |

## 6. Owner steps for the real-app test

Do these steps after the deploy of the code with MCP-00 (runbook `scout/ops/runbooks/deploy.md`). Time: about 20 minutes for each person.

### Step 1. Check the conditions

1. Make sure that the app is online at `https://app.scoutguide.net` (P0-08b).
2. Make sure that each person logged in to the Scout app one time and enrolled TOTP. The consent page refuses a user with no TOTP.
3. Keep the authenticator app near you. Each approval needs a new TOTP code.

### Step 2. Set Cloudflare (owner action 2.1)

1. Open the Cloudflare dashboard. Select the zone `scoutguide.net`.
2. Go to Security, then Bots. Set Bot Fight Mode to off.
   - Alternative: keep it on, and add IP Access rules with the action Allow for the Anthropic ranges `160.79.104.0/21` and `153.61.208.0/20` and for the Google ranges that Google publishes for MCP calls. An IP Access rule applies to the full zone, not to one path.
3. Go to "AI Crawler and Agent access policies". Set the agent behavior to "Allow (do not block)".
4. Make sure that no Cloudflare Access application covers `/mcp`, `/authorize`, `/token`, `/register` or `/.well-known/`.

### Step 3. Check the public endpoints

Run these commands on any computer:

```sh
curl -sI https://app.scoutguide.net/mcp
curl -s https://app.scoutguide.net/.well-known/oauth-protected-resource/mcp
curl -s https://app.scoutguide.net/.well-known/oauth-authorization-server
curl -s -o /dev/null -w '%{http_code}\n' -X POST https://app.scoutguide.net/register
```

Expected results:

1. The first command shows `HTTP/2 401` and a line `www-authenticate: Bearer resource_metadata="https://app.scoutguide.net/.well-known/oauth-protected-resource/mcp", ...`. It must not show a 3xx status.
2. The second command shows `"resource":"https://app.scoutguide.net/mcp"`.
3. The third command shows `"issuer":"https://app.scoutguide.net"` and `"client_id_metadata_document_supported":true`. It must not show `registration_endpoint`.
4. The fourth command shows `403`.

If the first command shows 403 with a Cloudflare page, go back to step 2. If it shows 421, read section 8, item 2.

### Step 4. Open a shell in the app container

Run the OAuth commands in the app container on the Unraid server:

```sh
docker exec -it scoutv2-app-1 python -m scout.auth.oauth_admin list
```

The list is empty before the first connection.

### Step 5. MCP Inspector (optional, on the laptop)

1. Make a client for the Inspector:

   ```sh
   docker exec -it scoutv2-app-1 python -m scout.auth.oauth_admin add-client "MCP Inspector" --redirect-uri http://localhost:6274/oauth/callback --public
   ```

   If the Inspector shows a different callback URL in its OAuth settings, use that URL.
2. On the laptop, run `npx @modelcontextprotocol/inspector@2.13.0` (released 2026-10-28).
3. In the Inspector, select the transport "Streamable HTTP". Type the URL `https://app.scoutguide.net/mcp`.
4. In the authentication settings, type the client ID from item 1. Leave the secret empty.
5. Start the OAuth flow. The Scout consent page opens. Type the user name, the password and a TOTP code. Select Approve.
6. Connect. List the tools. Call `get_overview`. The result shows the listing counts.
7. After the test, disable the Inspector client: `docker exec -it scoutv2-app-1 python -m scout.auth.oauth_admin disable <client ID>`.

### Step 6. Claude (owner, then the wife if she uses Claude)

1. On a computer, open claude.ai. Sign in to your own Claude account.
2. Go to Settings, then Connectors. Select "Add custom connector".
3. Type the name `Scout` and the URL `https://app.scoutguide.net/mcp`. Do not add a slash at the end.
4. If the dialog shows a choice for the client registration, select "Use Claude's published identity". Do not select "Register automatically". `/register` is closed.
5. Select Connect. The Scout consent page opens.
6. Check that the page shows "App: Claude" and the redirect URI `https://claude.ai/api/mcp/auth_callback`. Type your Scout user name, password and a TOTP code. Select Approve.
   After Approve, the Scout page goes to claude.ai. If the Scout page opened in a popup, the popup must close and Claude must show Scout as connected. If the popup stays open, or Claude does not show the connection, write this in section 7 (troubleshooting item 9).
7. Open the Claude app on the Android phone. Start a new chat. Tap "+", then Connectors. Turn on Scout.
8. Type: "Use Scout. Call get_overview and tell me the listing counts."
9. If Claude asks for permission, tap "Allow once". Check that the answer shows the counts and your Scout name.
10. Write the result in section 7.

### Step 7. Gemini (the wife, then the owner if he uses Gemini)

> **Changed by OAUTH-UI (2026-11-15).** The bind window, `add-gemini` and `rebind` are gone. Make the client in Admin, Settings tab, "OAuth Clients", "Add" (or `oauth_admin add NAME`). A client with a secret accepts each Google redirect URI. There is no time limit. The consent page shows "New redirect URI" in place of "First use of this client". Runbook `scout/ops/runbooks/mcp-oauth.md` step 3 has the current steps. Items 3 to 6 below stay valid.

Do steps 1 to 4 in one sitting. The bind window is 15 minutes.

1. The owner makes one client for the person:

   ```sh
   docker exec -it scoutv2-app-1 python -m scout.auth.oauth_admin add-gemini wife --bind-minutes 15
   ```

   The command shows the client ID and the client secret one time. Give them to the person on paper or on the screen. Do not send the secret by mail or chat.
2. The person opens Safari on the iPhone and goes to gemini.google.com. She signs in with her own Google account. Keep Activity must be on.
3. Tap Menu, then Settings, then Connected Apps (or Connectors, then "+ Custom"). Tap "Add a custom app". Type the URL `https://app.scoutguide.net/mcp`. Open "Advanced features" ("Show more"). Type the client ID and the client secret. Tap Next.
4. The Scout consent page opens. Check that it shows "First use of this client" and a redirect URI that starts with `https://oauth-redirect.googleusercontent.com/`. Type the Scout user name, the password and a TOTP code. Tap Approve.
   After Approve, the Scout page goes to the Google redirect URI. If the Scout page opened in a popup or a new tab, it must close and Gemini must show Scout as connected. If the popup stays open, or Gemini does not show the connection, write this in section 7 (troubleshooting item 9).
5. Open the Gemini app on the iPhone. Type: "@Scout give me the Scout overview with the listing counts."
6. Check that the answer shows the counts and her Scout name. Write the result in section 7. Also write if Gemini asked for a confirmation tap.
7. If the bind window closed before step 4, the page says so. Run `python -m scout.auth.oauth_admin rebind <client ID> --bind-minutes 15` and do steps 3 and 4 again.

### Step 8. Check the records on the server

1. Run `docker exec -it scoutv2-app-1 python -m scout.auth.oauth_admin list`. Expected: one client with `kind=claude` and one with `kind=gemini`. The Gemini client shows one redirect URI. Each one shows `tokens=` 2 or more.
2. Run this query. `<su>` is the superuser name of `host.env` (`scout` after the cutover):

   ```sh
   docker exec -it scoutv2-db-1 psql -U <su> -d scoutguide -c "SELECT at, client_kind, tool, status, user_id FROM ops.mcp_call ORDER BY id DESC LIMIT 10"
   ```

   Expected: rows with `claude` and `gemini`, tool `get_overview`, status `ok`, and the right user for each person.
3. Run `curl -s -o /dev/null -w '%{http_code}\n' -X POST https://app.scoutguide.net/register`. Expected: `403`.

## 7. Results (the owner fills in this table)

| Item | Date | Result | Note |
|---|---|---|---|
| Step 3: curl checks | | | |
| Step 5: MCP Inspector | | | |
| Step 6: Claude web connect (CIMD) | | | |
| Step 6: Claude Android, `get_overview` | | | |
| Step 7: Gemini web connect (manual client) | | | |
| Step 7: Gemini iPhone, `@Scout`, `get_overview` | | | Confirmation tap: yes or no |
| Step 8: `ops.mcp_call` rows | | | |

## 8. Troubleshooting

1. **403 page from Cloudflare on `/mcp` or `/token`.** A bot rule blocked the call. Do step 2 again. Bot Fight Mode cannot be skipped with a WAF rule.
2. **421 "Invalid Host header" on `/mcp`.** The Tunnel sent a different `Host` header. In the Tunnel public hostname for `app.scoutguide.net`, open "Additional application settings", then HTTP Settings. Set "HTTP Host Header" to `app.scoutguide.net`. Or check that `SCOUT_PUBLIC_ORIGIN` is `https://app.scoutguide.net`.
3. **Claude shows "registration failed" or tries `/register`.** The connector did not use CIMD. Remove the connector. Add it again and select "Use Claude's published identity". If the dialog has no such choice, select "Use your own OAuth client" and give a client from `add-client` with the redirect URI `https://claude.ai/api/mcp/auth_callback`.
4. **The consent page says that the redirect URI is not registered.** The page shows the URI that the app sent. For Claude: Anthropic changed its CIMD document. Tell the build agent the URI. For Gemini: the bind window closed, or the URI does not start with the Google prefix. Run `rebind`.
5. **Gemini does not show the "Advanced features" fields, or it needs a registration endpoint.** Google says that a server without Dynamic Client Registration needs the manual fields. Write what Gemini shows in section 7. MCP-01 then decides if Scout lists a registration endpoint that opens for 10 minutes only.
6. **Gemini uses a redirect host other than `oauth-redirect.googleusercontent.com`.** The bind refuses it. Write the host in section 7. MCP-01 can add the host to the rule.
7. **"Too many failed attempts".** Wait 15 minutes. The limit counts failures for each user name and each address.
8. **The tool call fails after one hour.** The client must refresh the token. Write the error in section 7.
9. **The popup stays open after Approve.** The Scout OAuth pages send `Cross-Origin-Opener-Policy: unsafe-none`, so the popup keeps its link to the Claude or Gemini window. Check the header: `curl -s -D - -o /dev/null 'https://app.scoutguide.net/authorize?client_id=x&client_id=y' | grep -i cross-origin-opener`. Expected: `unsafe-none`. If the header is correct and the popup still stays open, close the popup and reload the connector page. Write the browser and the result in section 7.

## 9. Open items for MCP-01

- Rate limit of `/token`: the limit counts failures for each visitor address. All Claude calls come from a few Anthropic addresses. A stranger who adds the Scout URL in Claude can cause failures from the same addresses and block the couple for 15 minutes. MCP-01 should count by client and address, or use a higher limit for `/token`.
- A used code that comes back does not revoke the tokens of the first exchange (the token rows have no link to the code).
- A TOTP code can be used again inside its 90-second window for a second approval.
- The 10-minute open window for `/register` (PLAN.md section 7.1) is not built. `/register` is always closed.
- Settings page for the clients and the revoke button (MCP-01 files `scout/web/src/routes/settings/ai/*`).
- The agent endpoint `/mcp/agent` is not built.
- The server instructions are a short spike text. CH-6 uses the text of PLAN.md section 7.6.
