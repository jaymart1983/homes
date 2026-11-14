# Code analysis: MCP server, AI features, n8n bridge

Date: 2026-11-14.
Part: MCP server, AI features, n8n bridge.
Size: 6 files, 805 lines.

## 1. Summary

- The MCP server has 34 tools. 14 tools read. 20 tools write.
- No write tool adds a row to a core data table. The tools write to the scrape queue, settings, secrets, collections, scrapers, pages, n8n and the SPA files.
- Read access to core data is thin. One tool searches listings by address text. One tool runs raw SQL.
- Authentication is one static bearer token with the `mcp` scope. There is no OAuth. Each token can call each tool.
- The `mcp` scope also gives full administrator access to the REST API.
- Seven tools are high risk or critical: `write_web_file`, `db_query`, `set_secret`, `enqueue_scrape`, `create_scraper` with `run_scraper`, and the n8n workflow tools.
- `db_query` is not read-only. The filter is a prefix test. The database role is probably a superuser.
- The server probably rejects each authenticated request that arrives through a public hostname. The MCP SDK default accepts only a localhost `Host` header. I did not test this.
- Claude phone access needs OAuth 2.0 with PKCE, discovery metadata and client registration. None of these exist in the code.
- The Gemini requirements are not confirmed. The sources conflict.
- The in-app AI features call the Anthropic API directly with `httpx`. Volume is manual and low. The prompts are specific to Boise.
- n8n has no necessary function. The repository holds no workflow file. No backend feature reads a workflow result.
- Verdict for most of this part: drop. Keep the mount pattern, the 401 wrapper pattern and the hashed token format. Rewrite the tool set as typed tools on the new schema.

## 2. Scope and method

I read each file in the list fully:

- `scout/backend/app/mcp_server.py` (384 lines)
- `scout/backend/app/routers/ai.py` (131 lines)
- `scout/backend/app/services/ai.py` (116 lines)
- `scout/backend/app/routers/n8n.py` (86 lines)
- `scout/backend/app/services/n8n.py` (66 lines)
- `scout/n8n/flows/README.md` (22 lines)

I read these files for context only:

- `scout/backend/app/main.py`, `permissions.py`, `db.py`, `config.py`
- `scout/backend/app/services/auth.py`, `secrets.py`, `scrapers.py`, `pages.py`, `collections.py`, `ntfy.py`
- Parts of `scheduler.py`, `routers/scrape.py`, `routers/pages.py`, `routers/meta.py`, `routers/tokens.py`, `services/news.py`, `services/weather.py`
- Parts of `scout/scraper/app/main.py` and `scout/backend/app/web/app.js`
- `scout/docker-compose.yml`, `scout/caddy/Caddyfile`, `scout/backend/requirements.txt`, `scout/backend/Dockerfile`
- The git log for the files in this part

I also read three external sources for the connector requirements. Section 16 lists them.

I did not read `.env` or `CREDENTIALS.local.txt`. I did not use SSH. I did not start or stop a container. I did not run the code. I did not query the live database.

Short file names such as `mcp_server.py` mean `scout/backend/app/mcp_server.py`.

## 3. Components

| # | Component | Files | Purpose | Quality | Verdict |
|---|---|---|---|---|---|
| 1 | MCP mount and transport | `mcp_server.py` 21, 358-384. `main.py` 27-30, 125-127 | Serve MCP on Streamable HTTP in the FastAPI process at `/mcp/`. | Fair | Refactor |
| 2 | MCP bearer authentication | `mcp_server.py` 361-381. `services/auth.py` 73-99 | Require an API token with the `mcp` scope. | Fair | Rewrite |
| 3 | Core data read tools | `mcp_server.py` 28, 57, 80 | Counts, address search, queue status. | Fair | Rewrite |
| 4 | Raw SQL tool `db_query` | `mcp_server.py` 43-53 | Let the AI run a SELECT. | Poor | Rewrite |
| 5 | Scrape control tool | `mcp_server.py` 69-76 | Let the AI queue a scrape job. | Poor | Rewrite |
| 6 | Settings and secrets tools | `mcp_server.py` 91-121 | Read and write settings. List and write secrets. | Poor | Drop |
| 7 | Notification tool | `mcp_server.py` 125-130 | Send an ntfy push. | Fair | Refactor |
| 8 | Collection tools (7) | `mcp_server.py` 135-187 | CRUD on user-defined JSONB records. | Fair | Drop |
| 9 | Scraper authoring tools (4) | `mcp_server.py` 192-222 | Define and run a scraper for any URL. | Poor | Drop |
| 10 | n8n workflow tools (7) | `mcp_server.py` 227-272 | Manage and trigger n8n workflows. | Fair | Drop |
| 11 | Page tools (3) | `mcp_server.py` 277-298 | Add SPA tabs from the server. | Fair | Drop |
| 12 | Web file tools (3) | `mcp_server.py` 302-354 | Read and overwrite live SPA files. | Poor | Drop |
| 13 | AI router | `routers/ai.py` | Four in-app AI endpoints and the AI feature switch. | Fair | Drop |
| 14 | AI service | `services/ai.py` | Call the Anthropic Messages API. Collect data for the weekend planner. | Fair | Drop |
| 15 | n8n router | `routers/n8n.py` | Status, workflow list, activate, single sign-on into n8n. | Fair | Drop |
| 16 | n8n service | `services/n8n.py` | Thin client for the n8n REST API and webhooks. | Good | Drop |
| 17 | n8n flows folder | `scout/n8n/flows/README.md` | Document how to connect n8n to the backend. | Fair | Drop |

## 4. MCP server

### 4.1 Mount and transport

Facts:

- The server is `FastMCP("scout", stateless_http=True, streamable_http_path="/")` (`mcp_server.py` 21).
- `main.py` mounts the ASGI app at `/mcp` (line 127). The endpoint URL is `/mcp/` with a trailing slash.
- The FastAPI lifespan starts the MCP session manager (`main.py` 29-30).
- The transport is Streamable HTTP. The mode is stateless. There are no resources and no prompts.
- The server has no `instructions` text for the AI client.
- No tool has an annotation such as `readOnlyHint` or `destructiveHint`. Each decorator is a bare `@mcp.tool()`.
- `requirements.txt` pins `mcp==1.30.0`. The comment at lines 32-34 says version 2 renamed `FastMCP` to `MCPServer` and changed the ASGI and session APIs.
- The Caddyfile has a host `mcp.scoutguide.net:8443`. The Caddyfile comment says these hosts are tailnet-only.
- The Cloudflare Tunnel sends `app.scoutguide.net` to the backend. Thus `https://app.scoutguide.net/mcp/` is probably the public MCP URL. The tunnel ingress rules are not in the repository.

### 4.2 Authentication model

Facts:

- `_BearerAuth` is an ASGI wrapper around the MCP app (`mcp_server.py` 361-381).
- The wrapper reads `Authorization: Bearer <token>`. It calls `verify_api_token`. It requires the scope `mcp`.
- A request that fails gets HTTP 401 with a JSON body. The response has no `WWW-Authenticate` header (lines 375-379).
- The check does not depend on `SCOUT_AUTH_REQUIRED`. MCP always requires a token. This is correct.
- A token has the form `scout_<8 hex>_<random>`. The random part comes from 30 random bytes (`services/auth.py` 80-81).
- The database stores the SHA-256 hash, a prefix, the scopes, an optional expiry time and `last_used_at`.
- An administrator makes a token at `POST /tokens`. The API shows the token one time. The default scope is `["mcp"]` (`routers/tokens.py` 25).
- To revoke a token, the administrator deletes the row. The effect is immediate.

Limits:

- No OAuth. No authorization server. No discovery metadata. No client registration. No refresh.
- No per-tool permission. Each `mcp` token can call all 34 tools. A read-only token is not possible.
- No user identity in a tool. The tool functions do not receive the token name or the user.
- No audit log of tool calls.
- No rate limit and no lockout.
- The `mcp` scope maps to all REST permissions (`permissions.py` 72-73). An MCP token is also a full administrator token for the REST API.
- The `/tokens` route can make new tokens. Thus a leaked MCP token can make more administrator tokens.

### 4.3 Tool list

Risk levels: Low, Medium, High, Critical. "Read*" means read by intent, but the code does not enforce it.

| # | Tool | Line | Read or write | Effect | Risk |
|---|---|---|---|---|---|
| 1 | `dashboard_summary` | 28 | Read | Count listings, campgrounds, events and active queue jobs. | Low |
| 2 | `db_query` | 43 | Read* | Run caller SQL that starts with `select`. | High |
| 3 | `search_listings` | 57 | Read | Match address text. Return 7 fields. | Low |
| 4 | `enqueue_scrape` | 69 | Write | Insert a job in `scrape_queue`. The job causes requests from the home IP address. | High |
| 5 | `scrape_queue_status` | 80 | Read | Show recent queue rows and errors. | Low |
| 6 | `get_setting` | 91 | Read | Read one `app_settings` key. | Low |
| 7 | `set_setting` | 99 | Write | Write any `app_settings` key. | Medium |
| 8 | `list_secrets` | 110 | Read | List secret names. No values. | Low |
| 9 | `set_secret` | 117 | Write | Store or replace any secret. | High |
| 10 | `send_notification` | 125 | Write | Send an ntfy push to the alerts topic. | Low |
| 11 | `list_collections` | 135 | Read | List collection schemas and record counts. | Low |
| 12 | `create_collection` | 142 | Write | Create a collection. Replace the schema if the name exists. | Low |
| 13 | `delete_collection` | 150 | Write | Delete a collection and its records. | Medium |
| 14 | `create_record` | 158 | Write | Add a JSONB record. | Low |
| 15 | `query_records` | 165 | Read | Filter records by JSONB match or by distance. | Low |
| 16 | `update_record` | 175 | Write | Replace the data of a record. | Low |
| 17 | `delete_record` | 183 | Write | Delete a record. | Low |
| 18 | `list_scrapers` | 192 | Read | List scraper specifications. | Low |
| 19 | `create_scraper` | 199 | Write | Store a scraper for any URL, with an optional schedule. | High |
| 20 | `run_scraper` | 211 | Write | Load the URL in the scraper browser now. Write rows to a collection. | High |
| 21 | `delete_scraper` | 218 | Write | Delete a scraper. | Low |
| 22 | `list_workflows` | 227 | Read | List n8n workflows. | Low |
| 23 | `get_workflow` | 234 | Read | Return a full workflow definition. Node parameters can hold credentials. | Medium |
| 24 | `create_workflow` | 241 | Write | Create an n8n workflow from a full definition. | High |
| 25 | `update_workflow` | 248 | Write | Replace an n8n workflow. | High |
| 26 | `activate_workflow` | 255 | Write | Enable or disable workflow triggers. | High |
| 27 | `delete_workflow` | 262 | Write | Delete an n8n workflow. | Medium |
| 28 | `trigger_n8n_webhook` | 269 | Write | POST a payload to an n8n webhook path. | Medium |
| 29 | `list_pages` | 277 | Read | List registry pages. | Low |
| 30 | `create_page` | 284 | Write | Add an SPA tab. A webhook page stores any URL that the backend fetches later. | High |
| 31 | `delete_page` | 294 | Write | Remove an SPA tab. | Low |
| 32 | `list_web_files` | 308 | Read | List the live SPA files. | Low |
| 33 | `read_web_file` | 314 | Read | Read one live SPA file. | Low |
| 34 | `write_web_file` | 325 | Write | Overwrite one live SPA file. | Critical |

Totals: 14 read tools, 20 write tools.

### 4.4 Tool coverage against the target

The target says the AI must read data and add data.

| Target data | Read tool now | Add tool now |
|---|---|---|
| Listings | `search_listings` by address text only. `db_query`. | None |
| Listing price history | `db_query` only | None |
| Events | `db_query` only | None |
| Campgrounds | `db_query` only | None |
| News | `db_query` only | None |
| Restaurants, coffee shops, wineries, breweries, shopping, entertainment | No table exists | `create_record` into a collection. The live `collections` table is empty. |
| Search by distance or map area | `query_records` on collections only | None |

Tool counts by subject:

- 3 tools read core data.
- 14 tools work on collections, scrapers and pages. These four tables are empty in the live database.
- 7 tools work on n8n. The owner removes n8n.
- 10 tools are administration tools: queue, settings, secrets, notification and web files.

## 5. AI features

### 5.1 Purpose

`routers/ai.py` has four endpoints:

| Endpoint | Lines | Permission | Function | `max_tokens` |
|---|---|---|---|---|
| `POST /ai/suggest` | 42-47 | `ai:use` and `dashboard:view` | Listing hotspots and weekend trips as JSON. | 1300 |
| `POST /ai/mail/summarize` | 70-82 | `ai:use` and `mail:view` | Summarize one mail message. | 300 |
| `POST /ai/mail/reply` | 85-96 | `ai:use` and `mail:view` | Write a draft reply. | 500 |
| `POST /ai/listing/take` | 103-131 | `ai:use` and one view permission | Give an opinion on one listing against the area median price per square foot. | 320 |

`services/ai.py` has three functions:

- `complete()` (18-35) sends one prompt to the Anthropic Messages API.
- `_gather_context()` (38-79) collects market areas, low price-per-square-foot listings, available campgrounds, events for 21 days and the weather.
- `suggest()` (82-116) sends that context and reads JSON from the response text.

### 5.2 Facts

- The model is `claude-sonnet-4-6` (`services/ai.py` 14). `services/news.py` 28 has the same value.
- The code calls `https://api.anthropic.com/v1/messages` with raw `httpx`. It does not use the Anthropic SDK.
- The API key comes from the encrypted secret store under the name `anthropic`. If no key exists, the result is `{"error": "no_key"}`.
- The SPA calls `/ai/suggest` only when the user clicks a button (`app.js` 603). No scheduled job calls the endpoints in this part.
- A feature switch `features.ai` in `app_settings` blocks all four endpoints on the server (`routers/ai.py` 20-39).
- There is no retry, no usage log and no spend limit.
- The prompts name the Treasure Valley, flips, a toddler, two dogs and travel-trailer camping (`services/ai.py` 88-90, `routers/ai.py` 126-129).
- The context queries use only `source_site='redfin'` (`services/ai.py` 46, 54).
- The mail endpoints send as many as 9,000 characters of mail text to the API (`routers/ai.py` 62).

### 5.3 Cost (estimate)

Prices are from the Anthropic model table cached on 2026-11-03. Claude Sonnet 4.6 costs 3 USD for each million input tokens. It costs 15 USD for each million output tokens. I assumed 4 characters for each token.

| Call | Input tokens (estimate) | Output tokens (maximum) | Cost for each call (estimate) |
|---|---|---|---|
| Suggest | 3,750 | 1,300 | 0.03 USD |
| Mail summarize | 2,350 | 300 | 0.012 USD |
| Mail reply | 2,350 | 500 | 0.015 USD |
| Listing take | 250 | 320 | 0.006 USD |

Estimate: 10 calls each day cost less than 10 USD each month. The cost is zero now because the containers do not run.

The same model table lists Claude Sonnet 5.5 at 2 and 10 USD, and Claude Haiku 5.5 at 0.10 and 0.50 USD. The hard-coded model is an older model at a higher price.

### 5.4 Assessment

The target scope does not list in-app AI features. The target gives AI access through MCP from the Claude and Gemini apps. With that access, the user can ask the AI app for a listing opinion or a trip plan. The in-app calls then duplicate that function and add an API cost and a stored API key.

The mail endpoints depend on the in-app mail client. The owner wants a full mailbox on a custom domain. A hosted mailbox probably replaces the in-app mail client.

Verdict: drop the AI router and the AI service from the first release. Keep the SQL ideas in section 12.

## 6. n8n bridge

### 6.1 Purpose

- `services/n8n.py` calls the n8n public REST API at `http://n8n:5678/api/v1` with a key from the secret store. It also posts to n8n webhooks.
- `routers/n8n.py` serves the Automations tab: status, workflow list, activate. It also has a single sign-on route.
- The single sign-on route authenticates to n8n with the n8n owner email and password from the secret store. It then gives the n8n session cookie to the browser (`routers/n8n.py` 25-51).
- `scout/n8n/flows/README.md` tells the reader how to point n8n HTTP nodes at three backend endpoints.

### 6.2 Does n8n have a necessary function?

No. Evidence:

1. `scout/n8n/flows/` holds only the README. The repository has no workflow definition.
2. The README says the built-in scheduler supersedes n8n for scheduling (line 3).
3. The orchestrator default is `python` (`config.py` 43, `docker-compose.yml`). The `n8n` mode only skips one step, `sync_locations` (`scheduler.py` 714-720). The queue worker stays in the backend in both modes.
4. The backend calls n8n from three places only: the Automations tab, the single sign-on route and the 7 MCP tools.
5. `trigger_webhook` has one caller: the MCP tool at `mcp_server.py` 272. No backend feature reads a workflow result.
6. Webhook pages can show n8n data. The live `pages` table is empty.
7. The backend sends alerts to ntfy directly. The README says this at line 19.

Cost of n8n in the current system:

- One container with the unpinned image `n8nio/n8n:latest`.
- About 110 tables in the same `public` schema as the Scout tables.
- The same database user and password as the backend.
- Port 5678 published on all host interfaces.
- A Caddy host that removes the frame protection headers.
- Single sign-on code that stores the n8n owner password.
- 7 MCP tools, one token scope, one permission group, one SPA tab and one orchestrator branch.

Verdict: drop n8n. This agrees with the owner's decision.

One item is unknown. I did not count the rows in the live n8n workflow table. If workflows exist, export them before the rebuild deletes the tables.

## 7. Defects and security problems

Severity: Critical, High, Medium, Low.

### 7.1 MCP server

| ID | Severity | File and line | Problem |
|---|---|---|---|
| M1 | Critical | `mcp_server.py` 325-354 | `write_web_file` replaces live SPA files such as `app.js` and `index.html`. A leaked token, or an AI that follows hostile text, can put a script into the app for both users. The web directory is a bind mount of the repository checkout. Thus the write also changes files on the host. |
| M2 | High | `mcp_server.py` 43-53 | `db_query` is not read-only. The filter tests only the prefix `select` and the absence of `;`. `SELECT ... INTO new_table` creates a table. A SELECT can call functions that change state, such as `setval`, `lo_unlink` and `pg_terminate_backend`. Not tested. |
| M3 | High | `mcp_server.py` 51-52. `db.py` 18. `docker-compose.yml` | The query runs with the backend database role. Compose uses the same variable for `POSTGRES_USER` and for the backend user. The official image makes that role a superuser. Server file functions such as `pg_read_file` are then available. The pool has no statement timeout and no read-only transaction. Eight `pg_sleep` calls can occupy the full pool (`max_size=8`). Not tested. |
| M4 | High | `mcp_server.py` 43-53 | `db_query` can read tables that hold secrets: `users` (`pw_hash`, `totp_secret` in plain text), `api_tokens` (hashes), `secrets` (ciphertext) and the n8n tables in the same schema. The result goes to the AI provider. |
| M5 | High | `mcp_server.py` 69-76. `scheduler.py` 618. `routers/scrape.py` 52 | `enqueue_scrape` does not validate `kind`. The REST route does. The tool has no quota. `params` is free. `{"approved": true}` skips the human approval gate for the CAPTCHA job. An AI in a loop can queue many Redfin and Zillow pulls from the home IP address. |
| M6 | High | `mcp_server.py` 199-214. `services/scrapers.py` 73-83. `scout/scraper/app/main.py` 226-246 | `create_scraper` and `run_scraper` load any URL in the scraper browser. There is no allowlist. The page text comes back through `query_records`. This is server-side request forgery into the home network and the Docker network. It also sends traffic from the home IP address to any site. |
| M7 | High | `mcp_server.py` 241-265. `docker-compose.yml` (n8n service) | The workflow tools create and activate any n8n workflow. A workflow can send requests from the home IP address. The n8n container holds the database user and password in its environment. A workflow node may be able to read them. That depends on the n8n version. Not tested. |
| M8 | High | `mcp_server.py` 117-121 | `set_secret` replaces any secret, for example `anthropic`, `n8n_api` or `n8n_owner_pw`. There is no name allowlist. The secret value passes through the AI chat and the logs of the AI provider. |
| M9 | High | `mcp_server.py` 21, 358 | The code passes no `host` and no `transport_security`. The SDK documentation says the default accepts only a localhost `Host` header and rejects each request behind a real hostname with HTTP 421. A security advisory says this default started in version 1.23.0. The pin is 1.30.0. The probable result: each authenticated request through `app.scoutguide.net` gets 421. A request with no token still gets 401 from the wrapper, so a test with no token looks correct. Not tested. Commit `1e2efe2` reports a correct handshake on staging but does not name the host. |
| M10 | Medium | `permissions.py` 72-73 | The `mcp` scope gives all REST permissions. A token that a phone app or an AI account stores is a full administrator credential. |
| M11 | Medium | `mcp_server.py` 99-106. `routers/n8n.py` 32, 48 | `set_setting` writes any key. It can change the AI cost switch `features`. It can change `n8n_url` and `app_url`, which are redirect targets and an iframe source. The value type is `dict` only, so the tool cannot set a boolean setting such as `n8n_embed` correctly. |
| M12 | Medium | `mcp_server.py` 284-290. `routers/pages.py` 55-76 | `create_page` with type `webhook` stores any URL. The backend fetches that URL with no allowlist when a user opens the page. Mode `embed_html` returns as many as 500,000 characters of HTML to the SPA. |
| M13 | Medium | `services/n8n.py` 59-66 | `trigger_webhook` joins the caller path to the base URL with no validation. A path with `../` segments may reach other n8n endpoints. The request has no API key, so the effect is limited to endpoints that need no key. Not tested. |
| M14 | Medium | `mcp_server.py` (all tools) | No audit log. No record shows which token called which tool with which arguments. |
| M15 | Low | `mcp_server.py` 49-53 | The LIMIT logic tests for the text `" limit "`. A string literal with that text prevents the added LIMIT. The code then loads the full result into memory before it cuts the list. `listing_snapshots` has 626,060 rows. A newline after LIMIT causes a second LIMIT and a syntax error. `limit` has no maximum. |
| M16 | Low | `mcp_server.py` 331-342. `scout/backend/Dockerfile` | `write_web_file` says it validates JavaScript with `node --check`. The backend image has no Node. The code ignores `FileNotFoundError` (339-340). Thus the validation does not run in the container. Where Node exists, `subprocess.run` blocks the event loop for as long as 20 seconds. |
| M17 | Low | `mcp_server.py` 302-304, 348-352 | `_safe_web` permits a name with a subdirectory. The backup path then has no parent directory and the write fails. Backup files go to `web/.bak/`. The `/ui` mount probably serves that directory with no authentication. Not tested. |
| M18 | Low | `mcp_server.py` 321, 353 | `read_web_file` fails on a binary file such as `scout.apk`. `write_web_file` can overwrite `scout.apk` with text. |
| M19 | Low | `mcp_server.py` 351 | `datetime.datetime.utcnow()` is deprecated. |
| M20 | Low | `main.py` 84-96. `mcp_server.py` 373 | Each MCP request causes two token lookups and two updates of `last_used_at`. The global middleware and the wrapper each do one. |
| M21 | Low | `main.py` 127. `Dockerfile` CMD | The endpoint is `/mcp/`. A request to `/mcp` gets a redirect. The SDK documentation says a redirect behind a TLS proxy points at `http://` unless uvicorn runs with `--proxy-headers`. The Dockerfile command has no such flag. |
| M22 | Low | `mcp_server.py` 57, 80, 165 | Several `limit` parameters have no maximum. |
| M23 | Low | `mcp_server.py` 43-53, 57-64, 80-86 | Several tools do not check `db.is_up()`. A database failure gives a raw exception text to the AI client. |

### 7.2 AI features

| ID | Severity | File and line | Problem |
|---|---|---|---|
| A1 | Medium | `routers/ai.py` 27-28, 32-33 | `_ai_enabled` returns True when the database is down or the `features` row is absent. A cost switch must fail closed. The docstring at 21-25 says the switch also blocks MCP. MCP has no AI tool, but `set_setting` can change the switch. |
| A2 | Low | `routers/ai.py` 115-120 | `listing_take` takes the area from the second comma part of the address. An address with no comma gives an empty area. The filter is then `ILIKE '%%'` and the median covers all listings. A city name can also match a street name. |
| A3 | Low | `routers/ai.py` 125 | The prompt says "JSON" but sends a Python `dict` text. Decimal values show as `Decimal('...')`. |
| A4 | Low | `services/ai.py` 106-111 | `suggest` finds JSON by a search for the first `{` and the last `}`. The code does not check `stop_reason`. A response that stops at `max_tokens` gives empty lists and no error. |
| A5 | Low | `services/ai.py` 28-35, 98-105. `services/news.py` 81 | Three copies of the raw HTTP call. No retry for HTTP 429 or 5xx. No usage log. No spend limit. Line 33 and line 103 assume the first content block is text. |
| A6 | Low | `services/ai.py` 14. `services/news.py` 28 | The model ID is hard-coded in two files. The model is an older model at a higher price than the current Sonnet. |
| A7 | Low | `services/ai.py` 88-90. `routers/ai.py` 126-129 | The prompts are specific to Boise and to one family profile. They do not fit the Salt Lake City target. |
| A8 | Low | `services/ai.py` 25, 97 | The code cuts input by character count. The cut can break the JSON context in the middle of a value. |
| A9 | Low | `routers/ai.py` 89 | `mail_reply` does not check for empty mail text. `mail_summarize` does (75-76). |
| A10 | Low | `routers/ai.py` 56-62, 77-96 | Inbound mail text goes into the prompt. The text is untrusted. The model has no tools here, so the effect is limited to the text of the summary or the draft. Mail content also goes to an external API. |

### 7.3 n8n bridge

| ID | Severity | File and line | Problem |
|---|---|---|---|
| N1 | Medium | `routers/n8n.py` 25-51. `main.py` 102. `permissions.py` 112-113 | `/n8n/sso` is exempt from the authentication gate. It gives the caller the n8n owner session. With `SCOUT_AUTH_REQUIRED=false`, `has()` returns True for each caller. Then each valid session and each API token, also a `read` token, gets n8n owner access. `false` is the default. |
| N2 | Medium | `docker-compose.yml` (n8n service) | n8n uses the same database, the same user and the same password as the backend. The image tag is `latest`. Port 5678 is published on all host interfaces. |
| N3 | Low | `routers/n8n.py` 34-42 | The route sends the n8n owner password from the secret store on each single sign-on click. |
| N4 | Low | `routers/n8n.py` 45, 77, 85 | The routes return the `httpx` error text to the client. The text can show internal URLs. |
| N5 | Low | `services/n8n.py` 11. `routers/n8n.py` 38 | Two copies of the `N8N_BASE_URL` default. |

### 7.4 Item outside this part

`scout/docker-compose.yml` holds a default value for `SCRAPER_CAPTCHA_TOKEN` in plain text. The same value is in `scout/caddy/Caddyfile`. I do not print the value. The scraper report or the core report must cover it.

## 8. Dead code and stale text

- `mcp_server.py` 5: the docstring says other phases register the collection, page, scraper and n8n tools. All 34 tools are in this file.
- `mcp_server.py` 1, `main.py` 125, `requirements.txt` 32: the comments name Claude Desktop only. No comment covers a phone client.
- `mcp_server.py` 339-340: the comment says the fallback applies when Node is absent. In the container this is the only path.
- `mcp_server.py` 135-222, 277-298: 14 tools work on `collections`, `collection_records`, `scrapers` and `pages`. These tables have zero rows in the live database.
- `mcp_server.py` 227-272: 7 tools work on n8n.
- `services/ai.py` 18-19: no caller passes the `model` parameter of `complete()`.
- `routers/ai.py` 26: a second import of `db` inside the function. Line 9 has the import.
- `routers/ai.py` 20-35: `_ai_enabled` has copies in `services/news.py` (near 230) and `routers/meta.py` (352-365).
- `routers/ai.py` 103: the permission list includes `route:view`. The owner removes the route planner.
- `routers/n8n.py` 18, 71, 81: the `request` parameter is not used.
- `scout/n8n/flows/README.md`: the folder has no flow file. Line 21 tells the reader to import flows at port 5678.
- `config.py` 43 and `scheduler.py` 714-720: the `orchestrator == "n8n"` branch has no use after n8n goes.
- `permissions.py` 50-51, 65-66 and `routers/tokens.py` 15: the `automations` permission group and the `n8n` token scope have no use after n8n goes.
- `app.js` 2294-2317: the Automations tab has no use after n8n goes.

## 9. Outbound network requests

"Home IP" means the request leaves the home network from the home IP address.

| # | Source | Target | Purpose | Home IP | Volume |
|---|---|---|---|---|---|
| 1 | `services/ai.py` 30, 100 | `https://api.anthropic.com/v1/messages` | AI completion for the four endpoints. | Yes | Manual. One request for each click. Estimate: 0 to 20 each day in use. Zero now. |
| 2 | `services/ai.py` 75 through `services/weather.py` 48 | `https://api.open-meteo.com/v1/forecast` | Weather for the weekend planner. | Yes | One request for each `/ai/suggest` call. A 1-hour cache applies. |
| 3 | `services/n8n.py` 27 | `http://n8n:5678/api/v1/...` | List, read, create, update, activate and delete workflows. | No. Docker network. | One request for each Automations tab load or MCP tool call. |
| 4 | `services/n8n.py` 63 | `http://n8n:5678/webhook/<path>` | Trigger a workflow. | No. Docker network. | One request for each MCP tool call. |
| 5 | `routers/n8n.py` 41 | `http://n8n:5678/rest/login` | Single sign-on into n8n. | No. Docker network. | One request for each click. |
| 6 | `mcp_server.py` 129 through `services/ntfy.py` | `http://ntfy:80/<topic>` | Push notification. | No. Docker network. | One request for each tool call. |
| 7 | `mcp_server.py` 214 through `services/scrapers.py` 80 | `http://scraper:9100/fetch_extract`, then any URL | Run a registry scraper. | The first step: no. The scraper browser then loads the target URL from the home IP. | One page load for each tool call. Zero now. The `scrapers` table is empty. |
| 8 | `mcp_server.py` 74 through the scheduler | Redfin, Zillow, event sites, Overpass and others | Scrape job that the AI queues. | Yes, through the scraper. | No limit in the tool. The scheduler lanes set the pace. Zero now. |
| 9 | `mcp_server.py` 290 through `routers/pages.py` 69 | Any URL in a webhook page | Fetch page data. | Yes, if the URL is external. | One request for each page view. Zero now. The `pages` table is empty. |

Indirect requests: an n8n workflow that an MCP tool creates can send any request from the home IP address. The workflow count in the live system is unknown.

Inbound requests: the MCP endpoint itself makes no outbound request. Claude sends connector traffic from the Anthropic network range `160.79.104.0/21` to the server.

No request in this part is a scrape request by itself. Rows 7, 8 and 9 let an AI client cause scrape traffic from the home IP address with no limit. That is the risk for the home IP reputation in this part.

## 10. What is missing for Claude and Gemini connectors

### 10.1 Claude

Source: the Anthropic page "Authentication for connectors" (section 16). The page says the same authentication infrastructure serves claude.ai, Claude Desktop, Claude mobile, Claude Code and Cowork.

The page lists three ways to authenticate:

1. OAuth 2.0. Each user authenticates with a personal account.
2. A static credential in a request header. The page says this type is in beta for a limited set of organizations. An organization Owner enters the value.
3. No authentication.

The current server fits type 2 only. Availability of type 2 for a personal Claude plan is not confirmed. Type 3 is not acceptable for this data. Thus the dependable path is OAuth.

| Requirement from the page | Current state |
|---|---|
| Answer an unauthenticated request with HTTP 401 and `WWW-Authenticate: Bearer resource_metadata="..."`. | Missing. The 401 has a JSON body only (`mcp_server.py` 375-379). |
| Serve protected resource metadata (RFC 9728). The `resource` value must equal the URL that the user enters, with the path. | Missing. |
| Serve authorization server metadata (RFC 8414 or OpenID Connect Discovery). | Missing. |
| Support client registration: Dynamic Client Registration with a `registration_endpoint`, or a Client ID Metadata Document, or a client ID that the user enters. | Missing. |
| Support the authorization code flow with PKCE method S256. | Missing. |
| Accept the redirect URI `https://claude.ai/api/mcp/auth_callback`. | Missing. |
| Token endpoint accepts `application/x-www-form-urlencoded`. | Missing. |
| Give refresh tokens. Rotate them for public clients. Return `invalid_grant` for a dead refresh token. | Missing. |
| Answer discovery, registration and token requests in 10 seconds. | Not applicable now. |
| Be reachable from the Anthropic range `160.79.104.0/21`. | Probably yes through the Cloudflare Tunnel host. No through the `:8443` tailnet hosts. A Cloudflare firewall rule can block the range. |
| Streamable HTTP transport. | Present. |

Other items for Claude:

- The server must accept the public `Host` header. See defect M9.
- A search summary of the Claude support article says the mobile app uses connectors that the user added on the web. The user cannot add a connector in the mobile app. I did not read that article directly.
- The same summary says the Free plan permits one custom connector.

### 10.2 Gemini

The owner says his wife's Gemini Pro account can add a custom MCP server. I did not confirm the requirements with an official Google page. The facts below come from search summaries of third-party guides and one Google developer page.

- The guides say the user adds a custom app on the web at Settings, Connected Apps, Custom apps, with the server URL. The app then shows in the Gemini mobile app.
- The guides say the server must use HTTPS with a certificate from a public authority and the Streamable HTTP transport.
- One vendor page says the "Add a custom app" option does not show on the Free and Pro plans. This conflicts with the owner's statement.
- One guide says OAuth and Dynamic Client Registration for `gemini.google.com` were not yet confirmed in late September 2026.
- Guides for Gemini Enterprise describe manual OAuth fields: authorization URL, token URL, client ID, client secret and scopes. They say that product has no Dynamic Client Registration.

Conclusion for the design: the OAuth server must support two client types. One type is a client that registers itself. The second type is a client with a static client ID and secret that the owner enters by hand. The redirect URI allowlist must be configurable. With both types, the Claude path and each reported Gemini path can work. The research phase must confirm the Gemini facts.

### 10.3 Missing for both

- A user identity for each token. The two users need separate tokens that link to the `users` rows.
- A role or scope for each tool. The AI of the member user must not get administrator tools.
- An audit log: user, tool, arguments, time, result.
- Tool annotations: read-only, destructive, idempotent. The MCP specification gives these hints to clients for approval prompts.
- Typed read tools for each target data type, with filters for area, distance, category, price and date.
- Typed add and update tools for the data types that the couple curates, with a source field such as `ai:<user>`.
- Limits on result size, and pagination.
- A server `instructions` text that tells the AI what the data is and which area is default.
- A stable public URL. The `resource` metadata must equal that URL.
- No tool that fetches a free URL, runs free SQL with write access, edits code or stores a secret.

## 11. Verdicts

| Component | Verdict | Reason |
|---|---|---|
| MCP mount and transport | Refactor | The pattern is correct: one process, tools call the same service functions. Set the transport security for the public host. Select the SDK major version on purpose. |
| MCP bearer authentication | Rewrite | The target needs OAuth for phone apps and a user identity for each call. Keep the hashed static token for machine clients only. |
| Core data read tools | Rewrite | Three thin tools do not cover the target data types. |
| `db_query` | Rewrite | A raw read tool has value for an AI. It needs a read-only database role, a read-only transaction, a statement timeout and views with no secret tables. If the owner does not want it, drop it. |
| `enqueue_scrape` | Rewrite | A "refresh this area" tool can stay if it validates the kind, has a quota and cannot set approval flags. With a paid data source, each call can cost money. |
| Settings and secrets tools | Drop | A secret must not pass through an AI chat. Settings belong in the UI. |
| Notification tool | Refactor | Keep the idea if the rebuild has push notifications. The future of ntfy is not decided. |
| Collection tools | Drop | The core report gives collections the verdict "drop". The live tables are empty. Typed tables replace them. |
| Scraper authoring tools | Drop | Server-side request forgery and home IP risk. The owner wants scrapers in code. |
| n8n workflow tools | Drop | The owner removes n8n. |
| Page tools | Drop | The pages registry goes. The live table is empty. |
| Web file tools | Drop | Critical risk. UI changes must go through the repository. |
| AI router and AI service | Drop | Not in the target scope. MCP access from the AI apps replaces these features. Each call costs money. |
| n8n router and n8n service | Drop | No necessary function. |
| n8n flows folder | Drop | The folder has no flow file. |

## 12. Code and ideas to use again

Code:

- The FastMCP mount in FastAPI with the session manager in the lifespan (`mcp_server.py` 21, 358. `main.py` 29-30, 127).
- The ASGI wrapper that answers 401 before the SDK runs (`mcp_server.py` 361-381). The Claude page asks for this shape. Add the `WWW-Authenticate` header.
- The API token format and storage: prefix, SHA-256 hash, scopes, expiry, last use (`services/auth.py` 73-99). Use it for machine clients such as the scraper container.
- The spatial filter `near = [lat, lng, radius_meters]` with `ST_DWithin` and distance order (`services/collections.py` `query_records`). Use it for a place search tool.
- The JSONB match filter `data @> $n::jsonb` (same function).
- The market SQL: median price by area with `percentile_cont`, and price per square foot rank (`services/ai.py` 43-57). The comparison query in `routers/ai.py` 117-120. These fit a `market_summary` tool for the Boise and Salt Lake City comparison.
- `_strip` for HTML to text (`routers/ai.py` 51-53).

Ideas:

- Tools call service functions in the same process. The REST API and the MCP server then share one code path.
- Tool names in `verb_noun` form with one-line descriptions.
- A status tool such as `dashboard_summary` as the first call for an AI.
- A secret store that shows names only and never shows values (`mcp_server.py` 110-113).
- A server-side switch for each feature that costs money (`routers/ai.py` 20-39). Make it fail closed.
- A human approval gate for a risky job (`scheduler.py` 616-628). Use the same idea for AI writes that delete or replace data.
- A backup before each overwrite (`mcp_server.py` 348-352). In the rebuild, use row versions or soft delete for AI writes.
- Exact version pins with the reason in a comment (`requirements.txt` 1-7, 32-34).
- A plain result for a missing key: `{"error": "no_key"}` (`services/ai.py` 21-23).

## 13. Risks for the rebuild

1. OAuth is new work. The current code has no base for it. It blocks phone access for both AI apps until it works. The Claude client is strict in several points: the 401 shape, the exact `resource` value, the 10-second limit.
2. The Gemini requirements are not confirmed. The plan level and the authentication type can differ from the Claude path.
3. The `Host` header check in the MCP SDK can cause a silent total failure behind the Cloudflare Tunnel. The symptom is HTTP 421 only for authenticated calls.
4. The MCP SDK has a breaking major version. Version 2 renamed the server class and changed the ASGI and session APIs. Select and pin the version at the start.
5. Prompt injection. The AI reads scraped text: listing remarks, event descriptions, news summaries and mail. If the same AI holds write tools, hostile text can cause writes. Keep tools typed. Give no free URL tool. Give no delete tool without a confirmation in the UI.
6. A raw SQL tool needs a separate read-only database role. The current backend role is probably a superuser. `users.totp_secret` is plain text.
7. The removal of n8n touches many places. The list is in section 6.2: about 110 tables, a container, a Caddy host and the single sign-on route. It also includes 7 MCP tools, a token scope, a permission group, an SPA tab and a scheduler branch. Workflows in the live database are unknown.
8. The removal of `write_web_file` stops UI edits through chat. If the owner used that workflow, he must know it goes.
9. An MCP token is now a full administrator token. If the rebuild keeps one shared token for the two AI apps, a leak from one phone exposes the full system.
10. Two users add data through two AI apps. With no user identity and no audit log, the source of a bad row is not traceable.
11. The target lists restaurants, coffee shops, wineries, breweries, shopping and entertainment. No table exists for these. The MCP add tools need that schema first.
12. An AI tool that starts a data refresh can spend the paid data budget. The assumed budget is about 50 USD each month. Each such tool needs a quota.
13. In-app AI features need an Anthropic API key and have no spend limit. If the owner keeps them, they add to the 50 USD budget.
14. Cloudflare rules for bots can block the Anthropic or Google network ranges. Test the connector from the real apps, not only from a local client.
15. The current tool set has 34 tools, and most are administration tools. A phone chat works better with a small typed set. Estimate: 12 to 18 tools.

## 14. Recommendations for the target

These are inputs for the design phase.

1. Keep one FastAPI process that serves the UI, the REST API and the MCP endpoint. This fits the three-container goal.
2. Add an OAuth 2.1 authorization server for the MCP resource. Use the existing users, passwords and TOTP for the consent page.
3. Support a self-registered client and a static client. See section 10.2.
4. Give each access token a user and a role. Map the role to tool groups: read, add, administrator.
5. Replace the tool set with typed tools on the new schema. Mark each tool as read-only or as a write.
6. If a raw SQL tool stays, connect it with a read-only role to views that exclude `users`, tokens and secrets. Set a statement timeout and a row limit in SQL.
7. Write each AI change with the user, the tool and the time. Use soft delete.
8. Remove the tools for secrets, settings, web files, scraper authoring, pages and n8n.
9. Remove n8n and its tables. Export workflows first if any exist.
10. Remove the in-app AI endpoints from the first release. Move the market SQL into MCP tools.
11. Configure the MCP transport security for the public hostname. Add a test that calls a tool through the public URL with a valid token.

## 15. Open questions

1. Did an AI client complete a tool call through a public hostname? Which hostname?
2. Does the Cloudflare Tunnel route only `app.scoutguide.net`, or also `mcp.scoutguide.net`?
3. Which scopes do the 2 live `api_tokens` rows have? When did a client last use them?
4. Does the live n8n hold workflows? Must the rebuild copy the logic of a workflow?
5. Does the owner want a read-only SQL tool for the AI, or typed tools only?
6. Which Claude plan does each user have? The Free plan reportedly permits one custom connector.
7. Does the Gemini Pro account show "Add a custom app"? Which authentication types does it accept?
8. Must the in-app AI features stay: dashboard suggestions, listing opinion, mail summary, mail reply, AI news curation?
9. Did the owner edit the UI through `write_web_file` in the past? Does he expect that function in the rebuild?
10. Can the AI start a data refresh? If yes, which quota applies?
11. Does the couple use ntfy push on a phone? This decides the future of `send_notification`.

## 16. Items not verified and sources

Not verified:

- I did not run the code. Each "not tested" mark in section 7 is an analysis of the source text.
- Defect M9 (HTTP 421) comes from the SDK documentation and an advisory, not from a test of version 1.30.0.
- The superuser status of the database role comes from the compose file and the behaviour of the official image.
- The n8n version is unknown because the tag is `latest`. The ability of a workflow node to read environment variables depends on the version.
- The `../` behaviour in defect M13 depends on URL normalization in `httpx`.
- The static file behaviour for `web/.bak/` depends on Starlette.
- All Gemini facts come from search summaries. I did not read an official Google page in full.
- The statements on Claude mobile and on the Free plan come from a search summary of the Claude support article.
- All costs and volumes are estimates.

Sources:

- Anthropic, "Authentication for connectors": https://claude.com/docs/connectors/building/authentication.md (read in full).
- MCP Python SDK, "Deploy and scale": https://py.sdk.modelcontextprotocol.io/run/deploy/ (read as a summary).
- Advisory CVE-2025-66416 for the `mcp` package: https://advisories.gitlab.com/pypi/mcp/CVE-2025-66416/ (search summary).
- Claude support article on custom connectors: https://support.claude.com/en/articles/11503834 (search summary).
- Google developer page on Gemini Apps Developer Mode: https://developers.google.com/connected-apps/mcp/dev-mode/usage (search summary).
- Third-party Gemini guides: https://zapier.com/blog/gemini-connectors/ and https://www.poster.ly/guides/gemini-guide (search summaries).
- Google Cloud community post on Gemini Enterprise custom MCP servers: https://medium.com/google-cloud/how-to-configure-gemini-enterprise-to-connect-to-a-custom-mcp-server-2e28adc96420 (search summary).
- Anthropic model and price table, cached 2026-11-03, from the Claude API reference that this analysis tool holds.
