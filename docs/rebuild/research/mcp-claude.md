# Research: a remote MCP server that Claude can use from the phone apps

Date: 2026-11-14.
Scope: the Claude side of target 1 (AI access). A different report covers Gemini.
Method: I read two repository files and the vendor documentation. Each important fact has a source URL.
Limit: the web search budget for this workflow ended near the end of the work. I fetched the remaining primary pages directly. Section 12 lists what I did not find.

## 1. Summary

- Claude connects to a custom remote MCP server from Anthropic's cloud, not from the phone. The server must be public, on HTTPS, with an IPv4 address.
- The transport is Streamable HTTP. Per-user access needs OAuth with PKCE (S256), protected resource metadata (RFC 9728) and authorization server metadata (RFC 8414).
- Claude has three client registration methods. They are a Client ID Metadata Document (CIMD), Dynamic Client Registration (DCR), and a client ID that the user types.
- All Claude plans permit custom connectors. The Free plan permits one. A connector that the user adds on the web is available in the iOS and Android apps.
- The current Scout MCP server cannot work as a per-user Claude connector. It accepts only a static bearer token. It returns a 401 without a `WWW-Authenticate` header.
- Recommendation: the Scout backend becomes its own OAuth authorization server. It uses the existing `users` table. It needs no additional service and no additional cost.
- Fallback: WorkOS AuthKit as an external identity provider. The cost is 0 USD at this size. It adds one external service and a second user directory.
- The existing Cloudflare Tunnel is sufficient. Four Cloudflare settings matter. Section 9 lists them.

## 2. Facts from the current code

Source files: `scout/backend/app/mcp_server.py`, `scout/backend/app/services/auth.py`, `scout/backend/app/main.py`, `scout/backend/requirements.txt`, `scout/db/migrations/008_api_tokens.sql`, `scout/db/migrations/014_roles.sql`.

- The server uses the official `mcp` SDK, pinned at `mcp==1.30.0`. A comment in `requirements.txt` says that version 2.x renamed `FastMCP` to `MCPServer` and caused a crash loop.
- The server object is `FastMCP("scout", stateless_http=True, streamable_http_path="/")`. `main.py` mounts it at `/mcp`.
- An ASGI wrapper, `_BearerAuth`, protects `/mcp`. It accepts only an API token that starts with `scout_` and has the `mcp` scope.
- On failure, the wrapper returns status 401 with a JSON body. It does not send a `WWW-Authenticate` header. There is no OAuth metadata route.
- `verify_api_token` returns the token name and the scopes. It does not return a user. The MCP layer cannot tell the two persons apart.
- The server has 34 tools. No tool has annotations.
- `db_query` accepts any text that starts with `select` and has no semicolon. It runs on the normal database pool. The code does not use a read-only database role.
- `set_secret` stores integration secrets. `write_web_file` replaces live SPA files. Seven tools manage n8n.
- The `users` table has an Argon2 password hash (pwdlib), an optional TOTP secret (pyotp) and a `role` column. The `roles` table holds permission lists.
- Web sessions use an HS256 JWT in the `scout_session` cookie. The lifetime is 30 days.
- `SCOUT_AUTH_REQUIRED` has the default value `false`. The JWT secret has a fixed development default when no secret is configured.

Effect: a claude.ai custom connector cannot authenticate each person to this server. Claude starts OAuth only on a 401 that has a `WWW-Authenticate` header. See question 1.

## 3. Question 1: what Claude requires in November 2026

### Transport

- Use Streamable HTTP. Claude also supports the older HTTP+SSE transport, which "is being deprecated". Source: https://claude.com/docs/connectors/building/index.md
- Claude reaches the server from Anthropic's infrastructure. This applies to claude.ai, Claude Desktop, Cowork and the mobile apps. Source: https://support.claude.com/en/articles/11175166-getting-started-with-custom-connectors-using-remote-mcp
- The hostname must resolve to a public IPv4 address. Connectors are IPv4-only. Claude rejects private and carrier-grade NAT addresses before it sends a request. Source: https://claude.com/docs/connectors/building/troubleshooting.md
- The URL must not redirect to a different host. Claude drops the `Authorization` header on such a redirect. Source: same page.
- Limits for claude.ai and Desktop: about 150,000 characters for one tool result, and 240 seconds for one tool call. Source: https://claude.com/docs/connectors/building/index.md
- Claude supports tools, prompts and resources. Claude does not support resource subscriptions, sampling, or draft capabilities. Source: same page.

### OAuth version

- Claude follows the MCP authorization specifications dated 2025-03-26, 2025-06-18 and 2025-11-25. Source: https://claude.com/docs/connectors/building/index.md
- Those specifications use the OAuth 2.1 draft (draft-ietf-oauth-v2-1-13), RFC 9728, RFC 8414, RFC 8707 and PKCE. Source: https://modelcontextprotocol.io/specification/2025-11-25/basic/authorization
- The newest MCP specification is dated 2026-07-28. It deprecates DCR, removes protocol sessions and removes the GET stream. Sources: https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization/client-registration and https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/streamable-http
- The Claude documentation does not list 2026-07-28 for authorization. I did not find which protocol version the Claude client sends.

### Points where Claude is stricter than the specification

Source for this list: https://claude.com/docs/connectors/building/authentication.md

1. The server must answer an unauthenticated request with status 401. Claude ignores a `WWW-Authenticate` header on a 200 response.
2. The 401 must carry `WWW-Authenticate: Bearer resource_metadata="<URL>"`. Without it, Claude probes `/.well-known/oauth-protected-resource/<mcp-path>` and then `/.well-known/oauth-protected-resource`.
3. The `resource` field in the metadata must equal the MCP URL that the user typed, with the path.
4. Claude uses only the first entry in `authorization_servers`.
5. Claude sends PKCE with `code_challenge_method=S256` on each authorization request. The metadata must list `"code_challenge_methods_supported": ["S256"]`.
6. Claude sends the RFC 8707 `resource` parameter. The server must check that each token is for this server.
7. The discovery, registration and token endpoints must answer in 10 seconds. A refresh request has 30 seconds.
8. The token endpoint must accept `application/x-www-form-urlencoded`. The registration endpoint uses `application/json`.
9. Claude refreshes a token after a 401, and also up to five minutes before the expiry. An expired refresh token must give the error code `invalid_grant`.
10. Claude adds the `offline_access` scope when the authorization server metadata lists it.
11. Claude caches the discovery documents for about five minutes for each server URL. Source: https://claude.com/docs/connectors/building/lazy-authentication.md

### Client registration methods

The "Add custom connector" dialog gives three choices. Source: https://claude.com/docs/connectors/custom/remote-mcp

| Choice in the dialog | Method | What the server needs |
| - | - | - |
| "Use Claude's published identity" (recommended) | CIMD | Metadata with `"client_id_metadata_document_supported": true` and `"none"` in `token_endpoint_auth_methods_supported` |
| "Register automatically" | DCR (RFC 7591) | A `registration_endpoint` in the metadata |
| "Use your own OAuth client" | Pre-registration | A client ID that the server already knows. The secret is optional. |

- Claude uses CIMD only when the metadata has both CIMD values. If not, Claude uses DCR. Source: https://claude.com/docs/connectors/building/authentication.md
- The CIMD URL for claude.ai web, Desktop, mobile and Cowork is `https://claude.ai/oauth/mcp-oauth-client-metadata`. I fetched the document on 2026-11-14. It lists one redirect URI and `"token_endpoint_auth_method": "none"`.
- The redirect URI for all hosted Claude apps is `https://claude.ai/api/mcp/auth_callback`. Source: https://claude.com/docs/connectors/building/authentication.md
- Claude Code is different. It uses its own CIMD and a loopback redirect on a variable port. Source: same page.
- With DCR, Claude registers a new client on each new connection. Source: same page. For two users this has no important effect.

### Other authentication types

- "No sign-in": anyone who has the URL can use the server. Source: https://claude.com/docs/connectors/custom/remote-mcp
- Request headers (a static API key or bearer token): "in beta and available to a limited set of organizations". The credential is shared. Claude's documentation says not to use it to identify a person. Sources: https://claude.com/docs/connectors/custom/remote-mcp and https://claude.com/docs/connectors/building/authentication.md
- The user cannot change the authentication settings of a connector later. The user must remove the connector and add it again. Source: https://claude.com/docs/connectors/custom/remote-mcp

## 4. Question 2: plans and phone apps

- Custom connectors by URL work on the Free, Pro, Max, Ultra, Team and Enterprise plans. Source: https://claude.com/docs/connectors/custom/remote-mcp
- The Free plan permits one custom connector. Source: same page.
- "A connected connector is available in your conversations on the web, desktop, and mobile." Source: https://claude.com/docs/connectors/getting-started.md
- The mobile app supports remote connectors. It does not support local desktop extensions. Source: same page.
- A connector that the user configures on the web or in Claude Desktop is available after the next log-in on iOS or Android. Source: https://support.claude.com/en/articles/11176164-use-connectors-to-extend-claude-s-capabilities
- "Installing connectors on mobile is currently in beta—Claude Desktop and web remain the primary path for custom connectors." Source: same article.
- In each conversation, the user enables the connector from the "+" menu, then "Connectors". Source: https://claude.com/docs/connectors/getting-started.md

Answer: yes. Add the connector one time on claude.ai. Then use it in the iOS and Android apps.

## 5. Question 3: a second person with a separate identity

- On the Free, Pro, Max and Ultra plans, each person adds the connector to their own Claude account. Source: https://claude.com/docs/connectors/custom/remote-mcp
- With OAuth, "each user signs in through the server's OAuth flow". Source: same page.
- Procedure for Scout:
  1. The owner adds `https://app.scoutguide.net/mcp` in his Claude account. He authenticates as the Scout admin user.
  2. His wife adds the same URL in her Claude account. She authenticates as the Scout member user.
  3. The server stores the Scout user with each token. Each tool call then has a known user and a known role.
- She can use a Free Claude account, because the Free plan permits one custom connector.
- A Team plan is not necessary. On a Team plan, an Owner adds the connector one time and each member authenticates separately. Source: same page.
- Do not use the request header method for this. It gives one shared credential and no identity.
- Gemini is a different client. The same OAuth server can serve it. Third-party articles say that the Gemini app uses DCR when the server has it, and manual client data when it does not. I did not verify this in Google's documentation. Source: https://dev.to/gde/supercharging-the-gemini-app-with-custom-mcp-connectors-skills-and-live-github-access-5ccn

## 6. Question 4: write tools, annotations and confirmation

### What the protocol says

- Each tool can have `annotations`: `title`, `readOnlyHint`, `destructiveHint`, `idempotentHint`, `openWorldHint`. Source: https://modelcontextprotocol.io/specification/2026-07-28/schema
- Defaults: `readOnlyHint` false, `destructiveHint` true, `idempotentHint` false, `openWorldHint` true. Source: same page.
- A tool without annotations therefore looks like a destructive write tool. All 34 current Scout tools are in this state.
- Annotations are hints. The specification says that a client must not trust annotations from a server that it does not trust. Source: same page.

### What Claude does

- Claude can ask for approval before a tool call. The user selects "Allow once" or "Always allow". Source: https://claude.com/docs/connectors/getting-started.md
- Each connector has a "Tool permissions" page. Each tool, or each group of tools, has one of three states: "Always allow", "Needs approval", "Blocked". Source: same page.
- Claude groups the permissions by type, "for example, read-only tools, write/delete tools". Source: https://support.claude.com/en/articles/11176164-use-connectors-to-extend-claude-s-capabilities
- The annotations "determine auto-permissions in Claude. Read-only tools can run without per-call confirmation, and destructive tools always prompt." Source: https://claude.com/docs/connectors/building/review-criteria.md
- That sentence comes from the directory review checklist. A different page says: "Directory and custom connectors run on the same infrastructure." Source: https://claude.com/docs/connectors/building/index.md
- In Research mode, Claude "can invoke tools from your connectors automatically without further approval". Source: https://support.claude.com/en/articles/11175166-getting-started-with-custom-connectors-using-remote-mcp
- I did not find the default permission state for the tools of a new custom connector.

### Rules for the Scout tools

1. Give each tool a `title`.
2. Set `readOnlyHint: true` on each read tool.
3. Set `destructiveHint: true` on each tool that changes or deletes data. For a tool that only adds rows, also consider `destructiveHint: false`, which the specification defines as "only additive updates".
4. Keep read and write in separate tools. Do not make one tool that does both. Source: https://claude.com/docs/connectors/building/review-criteria.md
5. Keep each tool name at 64 characters or fewer. Source: same page.
6. Enforce the role on the server. The token gives the user. The `roles` table gives the permissions. Do not rely on the Claude prompt.
7. Record the user and the client on each written row.

## 7. Question 5: Python options

Versions on PyPI on 2026-11-14: `mcp` 2.3.0 and `fastmcp` 4.2.0. The newest 1.x release of `mcp` that I saw is 1.30.0, dated 2026-09-07. Sources: https://pypi.org/pypi/mcp/json and https://pypi.org/pypi/fastmcp/json

### Official `mcp` SDK (2.x)

- The server class is `MCPServer`. The old import `mcp.server.fastmcp` fails in 2.x. Source: https://py.sdk.modelcontextprotocol.io/migration/
- The 1.x line "keeps receiving critical bug fixes and security patches". Source: same page.
- One deployed app serves the 2026-07-28 protocol and the older handshake protocol. "You configure nothing." Source: https://py.sdk.modelcontextprotocol.io/run/legacy-clients/index.md
- Resource server support is complete: `TokenVerifier`, `AuthSettings`, the RFC 9728 route, and the 401 with `resource_metadata`. Source: https://py.sdk.modelcontextprotocol.io/v2/run/authorization/
- A tool reads the caller with `get_access_token()`. Source: same page.
- The SDK can also embed an authorization server with `auth_server_provider=`. The documentation says: "New servers should not reach for it." Source: same page.
- Server-side CIMD is not in the SDK. Issue 1801 is open. The last comment is dated 2026-11-10. Source: https://github.com/modelcontextprotocol/python-sdk/issues/1801
- Behind a real hostname, the app rejects each request with `421 Misdirected Request` until the code sets `transport_security=` with the allowed hosts. Source: https://py.sdk.modelcontextprotocol.io/run/asgi/index.md

### FastMCP (PrefectHQ, 4.x)

- License: Apache-2.0. Version 4 uses the `mcp` 2.x types. Sources: https://pypi.org/pypi/fastmcp/json and https://github.com/PrefectHQ/fastmcp
- It mounts in FastAPI with `mcp.http_app(path="/")` and the app lifespan. Source: https://gofastmcp.com/docs/integrations/fastapi.md
- It serves both protocol eras from one deployment. Source: https://gofastmcp.com/docs/getting-started/whats-new.md
- Authentication patterns: `TokenVerifier` or `JWTVerifier`, `RemoteAuthProvider`, `OAuthProxy`, `OIDCProxy`, `OAuthProvider` (a full OAuth server), `MultiAuth`. Source: https://gofastmcp.com/servers/auth/authentication
- `OAuthProvider` is a subclass of the SDK class `OAuthAuthorizationServerProvider`. It creates the metadata, `/authorize`, `/token` and registration routes. I read this in the source file `fastmcp_slim/fastmcp/server/auth/auth.py` on 2026-11-14.
- The documentation calls the full OAuth server an "extremely advanced pattern that most users should avoid". Source: https://gofastmcp.com/servers/auth/full-oauth-server
- `OAuthProxy` has CIMD support, enabled by default since 3.0.0. It always needs an upstream provider. Source: https://gofastmcp.com/docs/servers/auth/oauth-proxy.md
- The source has a CIMD module (`cimd.py`) with fetch, validation, cache and SSRF protection. The base `OAuthProvider` does not advertise CIMD by itself.
- `AuthKitProvider` connects to WorkOS AuthKit in about five lines. Source: https://gofastmcp.com/docs/integrations/authkit.md

### External identity providers

| Provider | Cost at 2 users | Registration methods | Notes | Source |
| - | - | - | - | - |
| WorkOS AuthKit | 0 USD. Free for the first 1 million monthly active users. | DCR and CIMD, each enabled in the dashboard | The resource URL must be added as a resource indicator. A custom domain costs 99 USD each month and is optional. | https://workos.com/pricing and https://gofastmcp.com/docs/integrations/authkit.md |
| Auth0 | 0 USD (free plan, 25,000 monthly active users, from third-party pages) | DCR and CIMD (from third-party pages) | I did not verify the numbers on auth0.com. Auth0 serves only `/.well-known/openid-configuration`, which Claude accepts. | https://claude.com/docs/connectors/building/troubleshooting.md |
| Stytch | 0 USD (free tier, 10,000 monthly active users, from third-party pages) | DCR and CIMD (from third-party pages) | I did not verify the numbers on stytch.com. | https://github.com/robhunter/agentdeals/issues/2187 |
| Cloudflare Access, Managed OAuth | 0 USD (free plan for fewer than 50 users, from a search summary of Cloudflare's price page) | DCR | Access issues opaque tokens. The origin must validate the `Cf-Access-Jwt-Assertion` header. | https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/managed-oauth/ |

Warning for Cloudflare Access Managed OAuth: issue 410 in Anthropic's tracker reports that claude.ai web and mobile fail against it, while Claude Code works. The issue was closed as "not planned" on 2026-06-07. No person confirmed a root cause. Source: https://github.com/anthropics/claude-ai-mcp/issues/410

Plain Cloudflare Access (without Managed OAuth) cannot work. The MCP requests come from Anthropic's servers, which have no Access cookie.

### Comparison for this app

| Criterion | Own authorization server | External provider (AuthKit) | Cloudflare Access Managed OAuth | Static header token |
| - | - | - | - | - |
| Additional services | 0 | 1 | 0 (the owner has the account) | 0 |
| Monthly cost | 0 USD | 0 USD | 0 USD | 0 USD |
| Separate identity for each person | Yes, from the `users` table | Yes, from the provider. The app must map email to a Scout user. | Yes, from the Access JWT | No |
| Works with hosted Claude | Yes, with DCR or CIMD | Yes, with DCR or CIMD | Reported failure (issue 410) | Only if the account has the beta |
| Code that the app owns | Storage methods, log-in page, consent page | A token verifier and a user map | A JWT validator | Exists now |
| Main risk | The app owns security code | A second user directory and a vendor dependency | Not reliable with claude.ai | No identity. Beta access is not sure. |

## 8. Question 6: the app as its own authorization server

Answer: yes. The MCP specification permits it. The authorization server "may be hosted with the resource server or a separate entity". Source: https://modelcontextprotocol.io/specification/2025-11-25/basic/authorization

Claude's own example server "acts as its own authorization server". Source: https://claude.com/docs/connectors/building/lazy-authentication.md

### The smallest correct design

All routes are in the one backend container, on `https://app.scoutguide.net`.

1. `POST /mcp`. The MCP endpoint. It is a resource server. It accepts `Authorization: Bearer <token>`.
2. Without a valid token, `/mcp` returns 401 with `WWW-Authenticate: Bearer resource_metadata="https://app.scoutguide.net/.well-known/oauth-protected-resource/mcp"`.
3. `GET /.well-known/oauth-protected-resource/mcp` and `GET /.well-known/oauth-protected-resource`. Both return the same JSON:
   - `resource`: `https://app.scoutguide.net/mcp`
   - `authorization_servers`: `["https://app.scoutguide.net"]`
   - `scopes_supported`: for example `["scout:read", "scout:write"]`
   - `bearer_methods_supported`: `["header"]`
4. `GET /.well-known/oauth-authorization-server`. It returns the RFC 8414 metadata:
   - `issuer`, `authorization_endpoint`, `token_endpoint`, `registration_endpoint`
   - `response_types_supported`: `["code"]`
   - `grant_types_supported`: `["authorization_code", "refresh_token"]`
   - `code_challenge_methods_supported`: `["S256"]`
   - `token_endpoint_auth_methods_supported`: `["none"]`
5. `GET /authorize`. The user's browser opens this page.
   - Validate `client_id`, the exact `redirect_uri`, `code_challenge` with S256, and `resource`.
   - If there is no Scout session, show the normal Scout log-in form (password, then TOTP).
   - Show a consent page. Show the host of the redirect URI and the requested scopes.
   - After approval, redirect with a single-use code and the `state` value. Also send `iss` (RFC 9207), which the 2026-07-28 specification recommends.
6. `POST /token`. Form-encoded.
   - `authorization_code` grant: check the code, the client, the redirect URI and the PKCE verifier. Use each code one time.
   - `refresh_token` grant: issue a new access token and a new refresh token. Cancel the old refresh token. Give `invalid_grant` for a bad token.
7. `POST /register`. DCR with JSON. Store the client as a public client. Limit the rate and the number of clients.
8. Three small tables in Postgres: `oauth_clients`, `oauth_codes`, `oauth_tokens`. Store only the SHA-256 hash of each code and token. This is the pattern that `api_tokens` uses now.
9. Each token row holds the user, the client, the scopes, the `resource` value and the expiry time.
10. The token verifier for `/mcp` finds the token hash, checks the expiry and the `resource`, and loads the user and the role.

Design choices (estimates, not vendor requirements): access token lifetime 1 hour. Refresh token lifetime 90 days with rotation. Code lifetime 5 minutes.

### What a library gives

The SDK base class `OAuthAuthorizationServerProvider` (also behind FastMCP `OAuthProvider`) supplies steps 2, 3, 4 and the protocol checks of steps 5, 6 and 7. The app writes nine storage methods, the log-in page and the consent page. Source: https://gofastmcp.com/servers/auth/full-oauth-server

Estimate: 300 to 500 lines of Python for the storage methods, the two pages and the tables. This is an estimate.

### Conditions that make this safe

1. Make authentication mandatory. Remove the `SCOUT_AUTH_REQUIRED=false` default.
2. Remove the fixed development JWT secret. Stop the app if no secret is configured.
3. Keep TOTP in the `/authorize` log-in.
4. Match each redirect URI exactly. Claude's hosted redirect URI is one fixed value.
5. Keep all OAuth responses below 10 seconds.
6. Do not put tokens in a URL.
7. Do not put Cloudflare Access in front of `/mcp`, `/token`, `/register` or `/.well-known/*`.

### Later improvement: CIMD without open registration

- Add `"client_id_metadata_document_supported": true` to the metadata.
- Accept only an allowlist of client ID URLs. Start with `https://claude.ai/oauth/mcp-oauth-client-metadata`.
- Then the server can disable `/register` if Gemini does not need it.
- A fixed allowlist removes the request-forgery risk of fetching arbitrary URLs, which the specification describes. Source: https://modelcontextprotocol.io/specification/2025-11-25/basic/authorization

## 9. Question 7: Cloudflare Tunnel and Streamable HTTP

Answer: yes, a Cloudflare Tunnel passes Streamable HTTP. Anthropic's own test guide tells developers to use Cloudflare Tunnel for this. Source: https://claude.com/docs/connectors/building/testing.md

Anthropic's "MCP tunnels" product also uses `cloudflared`. It is only for the Enterprise plan, by request. It is not an option here. Source: https://claude.com/docs/connectors/mcp-tunnels/overview.md

### Settings that matter

1. **Response buffering.** "Proxied traffic through Cloudflare Tunnel is buffered by default unless the origin server includes the `Content-Type: text/event-stream` response header." A Streamable HTTP response is one JSON object or an SSE stream with that header. Both pass. Source: https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/troubleshoot-tunnels/common-errors
2. **Silence limit.** The Cloudflare Proxy Read Timeout is 125 seconds by default. Only Enterprise zones can change it. Older third-party pages say 100 seconds. Source: https://developers.cloudflare.com/fundamentals/reference/connection-limits/
   - Claude waits 240 seconds for a tool call. Cloudflare stops a silent response before that.
   - Keep each tool call below 100 seconds. For a long job, return a job ID and give a second tool that reads the status.
3. **Stateless mode.** Keep `stateless_http=True`. Then no long GET stream and no session are necessary. The 2026-07-28 specification removes both. Source: https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/streamable-http
4. **Bot rules.** Cloudflare's "Block AI bots" setting and Bot Fight Mode can block Claude. The requests come from Anthropic's outbound range with the user agent `Claude-User`. The symptom is a 403 that the app did not create. Source: https://github.com/anthropics/claude-ai-mcp/issues/49
   - Add a WAF skip rule or an IP Access rule for Anthropic's outbound ranges. The ranges are `160.79.104.0/21` and `153.61.208.0/20`. Source: https://platform.claude.com/docs/en/api/ip-addresses
   - Apply the rule to `/mcp`, `/token`, `/register` and `/.well-known/*`.
   - The `/authorize` page is different. The user's own browser opens it.
5. **Host header.** The Python SDK rejects an unknown `Host` header with status 421. Configure the allowed host `app.scoutguide.net`. Source: https://py.sdk.modelcontextprotocol.io/run/asgi/index.md
6. **No redirect on the MCP URL.** Run `curl -sI https://app.scoutguide.net/mcp`. The result must not be a 3xx status. The current code mounts a sub-app at `/mcp` with the inner path `/`. This pattern can redirect `/mcp` to `/mcp/`. I did not test it, because the containers are stopped.
7. **DNS.** The proxied Cloudflare hostname has public IPv4 addresses. This satisfies the IPv4 rule.
8. **Home IP address.** The tunnel is an outbound connection from the server to Cloudflare. Anthropic sees only Cloudflare addresses. MCP traffic does not show the home IP address to Anthropic and does not create scrape traffic.

### Caddy and the tunnel

`cloudflared` can send `app.scoutguide.net` directly to the backend port. The MCP path does not need Caddy. Cloudflare terminates TLS at its edge. The decision on Caddy belongs to the architecture report.

## 10. Question 8: recommendation

### Recommended: the Scout backend is its own OAuth authorization server

- Additional services: none. Additional cost: 0 USD each month.
- Containers: no change to the count. The OAuth routes are in the UI and API container. The tables are in the existing Postgres database.
- Library: FastMCP 4.x with a subclass of `OAuthProvider` and Postgres storage. Pin the version.
  - The official SDK 2.x with `auth_server_provider=` is equivalent. FastMCP's class is a subclass of the same SDK class.
  - FastMCP replaces the SDK token handler to return OAuth 2.1 error codes, and it has a CIMD module for the later improvement. I read both in its source.
- Client registration: enable DCR first. Claude's "Register automatically" choice then works. Third-party articles say that Gemini also uses DCR.
- Identity: each token belongs to one row in `users`. The role limits the write tools.
- Tools: write a new, small tool set with annotations. Do not keep `db_query`, `set_secret`, `write_web_file` or the n8n tools in their current form.
- Database reads for the AI: use a read-only Postgres role and a statement timeout for any query tool.

Why this design, when two library documents warn against it:

- The warnings are for teams that already have an identity provider. Scout has two users and one existing user table.
- Each external provider adds a service, an account and a second place where users exist. The owner asked for fewer parts.
- The exposed surface is small. `/authorize` needs a Scout password and TOTP. Claude's redirect URI is one fixed value.
- If a later SDK version removes the base class, five routes replace it. The estimate is 300 to 500 lines.

Verification before the owner relies on it:

1. Run the MCP Inspector against the public URL. Source: https://claude.com/docs/connectors/building/testing.md
2. Run the seven checks in Anthropic's diagnostic checklist. Source: https://claude.com/docs/connectors/building/troubleshooting.md
3. Add the connector on claude.ai with "Register automatically". Authenticate. Call one read tool and one write tool.
4. Open the Claude app on Android and on the iPhone. Enable the connector in a conversation. Call the same tools.
5. Repeat step 3 and step 4 with the second Claude account and the member user.

### Fallback: WorkOS AuthKit as the authorization server

- Use it if the own authorization server fails with Claude or with Gemini, or if the owner does not want to own the OAuth code.
- Cost: 0 USD each month at this size. Additional services: one.
- The Scout server is then only a resource server. FastMCP `AuthKitProvider` validates the tokens.
- Enable DCR or CIMD in the WorkOS dashboard. Add `https://app.scoutguide.net/mcp` as a resource indicator.
- The app maps the email in the token to a row in `users`.
- Disadvantage: the two persons have a second account at WorkOS. The log-in page is on a WorkOS domain unless the owner pays 99 USD each month for a custom domain. That price is above the budget and is not necessary.

### Not recommended

- Cloudflare Access Managed OAuth: reported failure with claude.ai web and mobile (issue 410).
- Static bearer token in a request header: beta for limited organizations, and no separate identity.
- "No sign-in" with a secret URL: no identity, and Anthropic's documentation says not to put credentials in a URL.

## 11. Key claims

| # | Claim | Source |
| - | - | - |
| 1 | Custom connectors by URL work on all Claude plans. The Free plan permits one. | https://claude.com/docs/connectors/custom/remote-mcp |
| 2 | A connected connector is available on the web, desktop and mobile. The mobile app supports remote connectors. | https://claude.com/docs/connectors/getting-started.md |
| 3 | Claude starts OAuth only on a 401 with a `WWW-Authenticate` header. It supports CIMD, DCR and a typed client ID. The hosted redirect URI is `https://claude.ai/api/mcp/auth_callback`. | https://claude.com/docs/connectors/building/authentication.md |
| 4 | Static request header authentication is a beta for a limited set of organizations and is a shared credential. | https://claude.com/docs/connectors/custom/remote-mcp |
| 5 | Annotations decide automatic permissions. Read-only tools can run without a confirmation for each call. Destructive tools always prompt. | https://claude.com/docs/connectors/building/review-criteria.md |
| 6 | The authorization server can be hosted with the resource server. | https://modelcontextprotocol.io/specification/2025-11-25/basic/authorization |
| 7 | Cloudflare Tunnel buffers a response unless the origin sends `Content-Type: text/event-stream`. | https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/troubleshoot-tunnels/common-errors |
| 8 | Cloudflare bot rules can block Claude's MCP requests. The fix is an allow rule for Anthropic's outbound IP range. | https://github.com/anthropics/claude-ai-mcp/issues/49 |
| 9 | claude.ai web and mobile are reported to fail against Cloudflare Access Managed OAuth. | https://github.com/anthropics/claude-ai-mcp/issues/410 |
| 10 | WorkOS AuthKit is free for the first 1 million monthly active users. | https://workos.com/pricing |

## 12. Items that I did not find

- The default permission state ("Always allow" or "Needs approval") for the tools of a new custom connector.
- The MCP protocol version that the Claude client sends in November 2026.
- A Google document for custom MCP connectors in the consumer Gemini app. The Gemini facts here come from third-party articles.
- Auth0 and Stytch free-tier numbers on the vendors' own price pages.
- A Cloudflare page that I fetched directly and that states the free user limit for Zero Trust. The number here comes from a search summary.
- A confirmed root cause for issue 410.

## 13. Questions for the owner

1. Which Claude plan does the owner have? Does his wife have a Claude account, or only Gemini?
2. Are "Block AI bots" or Bot Fight Mode enabled on the `scoutguide.net` zone?
3. Does the "Add custom connector" dialog in his account show a "Request headers" section? If it does, the static header beta is available to him.
4. Which data may the AI write? A short list of write tools is safer than a general record editor.

## 14. Sources

Anthropic:
- https://claude.com/docs/connectors/custom/remote-mcp
- https://claude.com/docs/connectors/getting-started.md
- https://claude.com/docs/connectors/building/index.md
- https://claude.com/docs/connectors/building/authentication.md
- https://claude.com/docs/connectors/building/lazy-authentication.md
- https://claude.com/docs/connectors/building/testing.md
- https://claude.com/docs/connectors/building/troubleshooting.md
- https://claude.com/docs/connectors/building/review-criteria.md
- https://claude.com/docs/connectors/mcp-tunnels/overview.md
- https://support.claude.com/en/articles/11175166-getting-started-with-custom-connectors-using-remote-mcp
- https://support.claude.com/en/articles/11176164-use-connectors-to-extend-claude-s-capabilities
- https://platform.claude.com/docs/en/api/ip-addresses
- https://claude.ai/oauth/mcp-oauth-client-metadata
- https://github.com/anthropics/claude-ai-mcp/issues/49
- https://github.com/anthropics/claude-ai-mcp/issues/410

MCP specification and SDKs:
- https://modelcontextprotocol.io/specification/2025-11-25/basic/authorization
- https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization
- https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization/client-registration
- https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/streamable-http
- https://modelcontextprotocol.io/specification/2026-07-28/server/tools
- https://modelcontextprotocol.io/specification/2026-07-28/schema
- https://py.sdk.modelcontextprotocol.io/v2/run/authorization/
- https://py.sdk.modelcontextprotocol.io/migration/
- https://py.sdk.modelcontextprotocol.io/run/legacy-clients/index.md
- https://py.sdk.modelcontextprotocol.io/run/asgi/index.md
- https://github.com/modelcontextprotocol/python-sdk/issues/1801
- https://pypi.org/pypi/mcp/json

FastMCP:
- https://gofastmcp.com/servers/auth/authentication
- https://gofastmcp.com/servers/auth/full-oauth-server
- https://gofastmcp.com/docs/servers/auth/oauth-proxy.md
- https://gofastmcp.com/docs/integrations/authkit.md
- https://gofastmcp.com/docs/integrations/fastapi.md
- https://gofastmcp.com/docs/deployment/http.md
- https://gofastmcp.com/docs/getting-started/whats-new.md
- https://github.com/PrefectHQ/fastmcp
- https://pypi.org/pypi/fastmcp/json

Cloudflare and identity providers:
- https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/troubleshoot-tunnels/common-errors
- https://developers.cloudflare.com/fundamentals/reference/connection-limits/
- https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/managed-oauth/
- https://developers.cloudflare.com/changelog/post/2026-03-20-managed-oauth/
- https://developers.cloudflare.com/cloudflare-one/access-controls/ai-controls/secure-mcp-servers/
- https://workos.com/pricing

Third-party pages (lower confidence):
- https://dev.to/gde/supercharging-the-gemini-app-with-custom-mcp-connectors-skills-and-live-github-access-5ccn
- https://github.com/ryansull/syncshelf/issues/3
- https://zenn.dev/tomodo_ysys/articles/cloudflare-access-managed-oauth-mcp?locale=en
- https://github.com/robhunter/agentdeals/issues/2187

## Verification

Date: 2026-11-14.
Method: a second agent opened each primary source again and tried to find evidence against each claim.
The agent read the two GitHub issues and all their comments through the public GitHub API.
The agent read the library source at the release tags `v2.3.0` (`mcp`) and `v4.2.0` (`fastmcp`).
Limit: the web search budget of this workflow was used up. The agent made no web search. All evidence comes from primary pages that the agent fetched directly.
Limit: the agent did not test a connector in the Claude apps.
The claim numbers follow the claim list of the verification task. They do not follow the table in section 11.

### Verdicts

| # | Claim (short) | Verdict | Evidence URL |
| - | - | - | - |
| 1 | Custom connectors by URL work on Free, Pro, Max, Ultra, Team and Enterprise. Free permits one. | Confirmed | https://claude.com/docs/connectors/custom/remote-mcp |
| 2 | A connected connector is available on web, desktop and mobile. Mobile supports remote connectors. Mobile install is in beta. | Confirmed | https://support.claude.com/en/articles/11176164-use-connectors-to-extend-claude-s-capabilities |
| 3 | Claude starts OAuth only on a 401 with `WWW-Authenticate`. CIMD, DCR, typed client ID. PKCE S256. Fixed redirect URI. 10 seconds. | Corrected | https://claude.com/docs/connectors/building/troubleshooting.md |
| 4 | Authorization specifications 2025-03-26, 2025-06-18, 2025-11-25. Streamable HTTP. 240 seconds. About 150,000 characters. | Confirmed | https://claude.com/docs/connectors/building/index.md |
| 5 | Static request header authentication is a beta for limited organizations and is a shared credential. | Confirmed | https://claude.com/docs/connectors/building/authentication.md |
| 6 | Annotations decide automatic permissions. Destructive tools always prompt. Defaults: `readOnlyHint` false, `destructiveHint` true. | Corrected | https://claude.com/docs/connectors/getting-started.md |
| 7 | The authorization server can be hosted with the resource server. | Confirmed | https://modelcontextprotocol.io/specification/2025-11-25/basic/authorization |
| 8 | Cloudflare Tunnel buffers a response unless the origin sends `text/event-stream`. Proxy Read Timeout is 125 seconds, Enterprise only. | Confirmed | https://developers.cloudflare.com/fundamentals/reference/connection-limits/ |
| 9 | Cloudflare bot rules can block Claude's MCP requests (`Claude-User`). The fix is a WAF skip rule or an IP Access rule. | Confirmed | https://github.com/anthropics/claude-ai-mcp/issues/49 |
| 10 | claude.ai web and mobile are reported to fail against Cloudflare Access Managed OAuth. Closed as "not planned". No confirmed root cause. | Confirmed | https://github.com/anthropics/claude-ai-mcp/issues/410 |

### Evidence for each verdict

1. Confirmed. The page lists "Free, Pro, Max, Ultra, Team, and Enterprise plans". It says: "On the Free plan, you can add one custom connector." The support article 11176164 says the same.
2. Confirmed. The first two sentences are on https://claude.com/docs/connectors/getting-started.md. The beta sentence is not on that page. It is in the support article 11176164: "Installing connectors on mobile is currently in beta—Claude Desktop and web remain the primary path for custom connectors."
3. Corrected. See "Correction for claim 3". All other parts of the claim agree with https://claude.com/docs/connectors/building/authentication.md.
4. Confirmed. The limits are in the table column "claude.ai and Desktop". The page says that HTTP+SSE "is being deprecated in favor of Streamable HTTP".
5. Confirmed. Both Anthropic pages say "in beta and available to a limited set of organizations". The authentication page says: "every member's requests carry the same key, so don't use it to identify which user is calling".
6. Corrected. See "Correction for claim 6". The quoted sentence is word for word in https://claude.com/docs/connectors/building/review-criteria.md. The defaults are in the schema source for 2025-11-25 and for 2026-07-28: https://raw.githubusercontent.com/modelcontextprotocol/modelcontextprotocol/main/schema/2026-07-28/schema.ts
7. Confirmed. The specification says: "It may be hosted with the resource server or a separate entity."
8. Confirmed. The buffering sentence is word for word on the Cloudflare Tunnel page. That page is now at https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/troubleshoot-tunnels/common-errors/. The table row on the connection limits page is: "Proxy Read Timeout | 125 | 524 | Yes, for Enterprise zones".
9. Confirmed. The issue state is "closed" with the reason "completed" (2026-05-12). An Anthropic collaborator wrote the fix in the last comment. A user's Cloudflare event log in the issue shows the user agent `Claude-User` and a 403 block on `/mcp`.
10. Confirmed. The issue state is "closed" with the reason "not_planned". It was opened and closed on 2026-06-07. The Anthropic comment gives a probable cause (the Cloudflare Access log-in page blocks the sign-in). The same comment says that Anthropic's logs cannot distinguish that cause from a closed browser tab. Three later user comments report the same failure. One of them proposes the RFC 8707 `resource` parameter as the cause. No Anthropic person confirmed a cause. One user also reports the failure in the Claude desktop app.

### Correction for claim 3

- The 401 status is necessary. Claude ignores a `WWW-Authenticate` header on a 200 response.
- The `WWW-Authenticate` header is not strictly necessary. Anthropic's troubleshooting page says: "if your `401` response doesn't include a `WWW-Authenticate` header with a `resource_metadata` pointer, Claude looks for protected resource metadata and authorization server metadata at the standard `/.well-known/` paths on your MCP server's origin".
- Anthropic's authentication page calls this probe "a fallback". It names the header as the most reliable path.
- Correct statement: Claude starts OAuth only on a 401. Claude finds the metadata from the `resource_metadata` value in the header, or from the well-known paths when the header is absent.
- Section 2 of this report still has the correct conclusion. The current Scout server sends a 401 without the header and has no metadata route. Claude cannot find an authorization server there.
- Section 3, item 2 of this report already describes the probe correctly.

### Correction for claim 6

- "Destructive tools always prompt" is a sentence from the directory review checklist. Other Anthropic pages show that the prompt is a default, not a fixed rule.
- The getting-started page says: "Select **Allow once** to continue, or **Always allow** to skip the prompt for that tool from now on."
- The support article 11176164 says that permissions are grouped by type, "for example, read-only tools, write/delete tools". For each group or tool the user selects "Always allow", "Needs approval" or "Blocked".
- The support article 11175166 says that in Research mode Claude "can invoke tools from your connectors automatically without further approval".
- Correct statement: annotations set the permission group and the default prompt behavior. A user can set "Always allow" for a tool. The prompt is not a safety control that the server can rely on.
- The agent did not test in the product if "Always allow" is available for a tool with `destructiveHint: true`.
- Effect: the rule "enforce the role on the server" in section 6 is necessary. It is already in the recommendation.

### Does the recommendation stay correct?

Yes. No corrected fact changes the design. The own OAuth authorization server in the UI and API container stays the recommended design. The cost stays 0 USD.

The agent found five implementation details that the recommendation must include. Each one comes from a primary source.

1. **Token endpoint authentication method in the metadata.** The SDK function `build_metadata` in `mcp` 2.3.0 sets `token_endpoint_auth_methods_supported` to `["client_secret_post", "client_secret_basic"]`. FastMCP 4.2.0 `OAuthProvider` calls that function. The library does not advertise `"none"` by default.
   - DCR does not need `"none"`. Issue 49 shows a successful Claude token exchange against this default metadata.
   - CIMD needs `"none"`. For the later CIMD step, the subclass must replace the metadata route.
   - Source: https://raw.githubusercontent.com/modelcontextprotocol/python-sdk/v2.3.0/src/mcp/server/auth/routes.py
2. **"Store only hashes" applies to codes and tokens, not to a client secret.** The SDK registration handler creates a client secret unless the client requests the method `none`. The SDK `ClientAuthenticator` compares the stored secret with the secret in the request. A hash of the client secret does not work with that code.
   - Source: https://raw.githubusercontent.com/modelcontextprotocol/python-sdk/v2.3.0/src/mcp/server/auth/middleware/client_auth.py
3. **Mount position.** The FastMCP documentation says that a mount under a path prefix moves `/authorize`, `/token` and `/register` below the prefix. The well-known routes must then be mounted at the root by the app. The root paths in section 8 are correct only when the FastMCP app is at the root with the internal path `/mcp`. The current code mounts a sub-app at `/mcp`.
   - Make the Cloudflare rule paths agree with the real paths.
   - Source: https://gofastmcp.com/docs/deployment/http.md (section "Mounting Authenticated Servers")
4. **Host check.** The 421 response is a behavior of the official SDK. The SDK source returns status 421 for a host that is not in the list. In FastMCP 4.x the host guard is off by default (`host_origin_protection=False`). To enable it, set `host_origin_protection=True` and `allowed_hosts=["app.scoutguide.net"]`.
   - Source: https://gofastmcp.com/docs/deployment/http.md (section "Host and Origin Protection")
5. **Cloudflare bot settings on a Free plan.** Cloudflare says: "You cannot bypass or skip Bot Fight Mode using WAF custom rules or Page Rules." Bot Fight Mode does not trigger "if an IP Access rule matches the request first". An IP Access rule applies to the zone, not to a path.
   - If Bot Fight Mode is on, a skip rule for `/mcp`, `/token`, `/register` and `/.well-known/*` has no effect on it. Use an IP Access rule (Allow) for the two Anthropic ranges, or disable Bot Fight Mode.
   - A WAF skip rule with paths works only for rules that run on the Ruleset Engine.
   - The "Block AI bots" setting has a new name: "AI Crawler and Agent access policies". It has a separate "Agent" behavior. Cloudflare recommends "Allow (do not block)" for Personal Agents. New zones use Allow by default. The `scoutguide.net` zone is not new, so the owner must check its setting.
   - The agent did not verify which Cloudflare behavior class contains the `Claude-User` MCP requests.
   - Sources: https://developers.cloudflare.com/bots/get-started/bot-fight-mode/ and https://developers.cloudflare.com/bots/additional-configurations/block-ai-bots/

### Other facts that the agent checked

- Anthropic's IP address page lists two outbound IPv4 ranges: `160.79.104.0/21` and `153.61.208.0/20`. The authentication page names only `160.79.104.0/21`. Use both ranges. Source: https://platform.claude.com/docs/en/api/ip-addresses
- PyPI on 2026-11-14: `mcp` 2.3.0 (2026-10-02), `mcp` 1.30.0 (2026-09-07), `fastmcp` 4.2.0 (2026-11-13). These agree with section 7.
- `fastmcp` 4.2.0 is one day old. PyPI shows 22 releases of the 4.x line from 2026-08-31 (4.0.0) to 2026-11-13 (4.2.0), pre-releases not included. Pin an exact version and test it before use. Source: https://pypi.org/pypi/fastmcp/json
- `fastmcp-slim` 4.2.0 requires `mcp<3.0.0,>=2.3.0` for the server extra. Source: https://pypi.org/pypi/fastmcp-slim/4.2.0/json
- FastMCP 4.2.0 `OAuthProvider` is a subclass of the SDK class `OAuthAuthorizationServerProvider`. It replaces the SDK token handler. Source: https://raw.githubusercontent.com/PrefectHQ/fastmcp/v4.2.0/fastmcp_slim/fastmcp/server/auth/auth.py
- The SDK class has nine storage methods and one more method, `exchange_identity_assertion`. The agent did not check if that method is optional.

### Items that the agent did not verify

- The behavior of the Claude apps in a real test. This applies to the mobile apps, to the permission prompts and to the DCR request body.
- The default permission state for the tools of a new custom connector. Section 12 also lists this item.
- A change in the status of issue 410 outside the issue page. No web search was possible.
