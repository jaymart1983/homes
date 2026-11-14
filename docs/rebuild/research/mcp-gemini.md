# Gemini and a custom remote MCP server

Research date: 2026-11-14.
Topic: how Gemini can use the Scout MCP server in November 2026.
Scope: personal use, two users, one iPhone user with a Google AI Pro subscription.

## Method and limits of this research

- I read `scout/backend/app/mcp_server.py`, `scout/backend/app/main.py` and `scout/backend/requirements.txt`.
- I read Google help pages, Google developer documentation and Google price pages. Each fact has a source URL.
- I did not test the Gemini app. No test account was available.
- The web search budget of this session ended before I could examine OAuth libraries in depth. Section 11 lists the items that I did not confirm.
- Each cost estimate has the label "estimate".

## 1. Short answer

- The owner's statement is correct. The consumer Gemini app can add a custom remote MCP server. Google names this function "custom apps".
- You add the server one time in the Gemini web app. After that, the Gemini app on iPhone and Android can use it.
- Google documents one authentication method for custom apps: OAuth with the authorization code grant and PKCE.
- The current Scout MCP server uses a static bearer token. The documented Gemini flow has no field for a static token. Scout must add an OAuth layer.
- The same OAuth layer also serves Claude. One server can serve both AI apps.
- Recommended design: one Scout MCP server with OAuth, added as a custom app in the Gemini account of the owner's wife. Added cost: 0 USD each month.
- Fallback design: an "Ask Scout" chat screen in the Scout app. The backend calls the Gemini API with the Scout tools. Estimated cost: 2 to 10 USD each month for light use.

## 2. Current Scout MCP server (facts from the code)

- The server uses `FastMCP("scout", stateless_http=True, streamable_http_path="/")`. The transport is Streamable HTTP.
- `main.py` mounts the server at `/mcp`.
- `requirements.txt` pins `mcp==1.30.0`. A comment says that version 2 changed the API and caused a crash loop.
- Authentication: the `_BearerAuth` wrapper needs an `Authorization: Bearer scout_...` token with the `mcp` scope. The tokens are in the `api_tokens` table.
- The server has no OAuth endpoints. It has no discovery metadata.
- The server registers 34 tools.
- Seven tools control n8n. The owner decided to remove n8n.
- Some tools are administrator tools: `set_secret`, `set_setting`, `write_web_file`, `create_scraper`, `delete_collection`.
- `db_query` only checks that the text starts with `select` and has no semicolon. It does not use a read-only database role.
- No tool has MCP annotations such as `readOnlyHint` or `destructiveHint`.

## 3. Question 1: can the consumer Gemini app add a custom remote MCP server?

Yes. The status on 2026-11-14 is "available, with limits".

Facts from the Google help page "Connect & manage custom apps for Gemini Apps":

- You add a custom app with the URL of its MCP server.
- "You can only connect custom apps in the Gemini web app."
- After the connection, you can use the custom app in the Gemini mobile app and in the Gemini web app.
- On an iPhone, you open gemini.google.com in a browser to add the custom app. The iPhone app cannot add it.
- To make Gemini use the custom app for one prompt, type `@` and select the app.
- Gemini asks for a manual confirmation before each write action.
- Google does not control, monitor or secure a custom MCP server.

Requirements from the same page:

- The user is 18 or older and is in the United States.
- The user signs in with a personal Google Account. Work accounts and school accounts are not supported.
- Keep Activity is on. Custom apps are unavailable when Keep Activity is off.
- The language is English.
- The MCP server follows the standard MCP specifications.
- The page states no subscription tier.

History:

- Google started the rollout of MCP support for Gemini Spark on 2026-06-30. At that time Spark was for Google AI Ultra subscribers.
- Google later renamed Spark to "Task". Tasks need a Google AI Pro or Ultra subscription.
- The current help page title names "Gemini Apps", not Spark. The page says that custom apps work in chats and in tasks.

Sources:

- https://support.google.com/gemini/answer/17209137?hl=en
- https://support.google.com/gemini/answer/17209137?hl=en&co=GENIE.Platform%3DiOS
- https://support.google.com/gemini/answer/13695044?hl=en
- https://support.google.com/gemini/answer/17094507?hl=en
- https://9to5google.com/2026/06/30/gemini-spark-apps-more/

## 4. Question 2: which Google products support a custom MCP server?

| Product | Custom remote MCP server | Status | Use on an iPhone |
|---|---|---|---|
| Gemini app (consumer, web and mobile) | Yes, as a "custom app" | Available. US, English, personal accounts, age 18 or more. | Yes, after you add the app on the web |
| Gemini Apps Developer Mode (gemini.google.com/devmode) | Yes. It is a test workspace for an MCP server. | Available on the web | No. It is a web debug tool. |
| Connected Apps Platform (public listing in Gemini and Search) | Yes. A developer registers an MCP server for review. | Preview. The documentation pages have the date 2026-10-28. | Not applicable. Scout does not need a public listing. |
| Gemini CLI | Yes. It has an MCP client for stdio, SSE and Streamable HTTP. | Since 2026-06-18 it does not serve Google AI Pro, Ultra or free individual accounts. It still works with a paid API key or an enterprise license. | No |
| Antigravity CLI and Antigravity app (the replacement) | Yes, in `mcp_config.json` with `serverUrl` | Available | No |
| Gemini Enterprise (Google Cloud) | Yes, as a "custom MCP server data store" | Available. An administrator must change an organization policy. | Not confirmed |
| Gemini Enterprise, Business edition | Yes. A team administrator adds the server in "Connected apps". | Pre-GA | Not confirmed |
| Gemini in Google Workspace (work or school account) | No custom server found. The consumer help page excludes work and school accounts. | Not found | No |
| Google AI Studio (playground) | Not found. A forum post from 2026-09-01 asks for this function. | Not found | No |
| Gemini API (Interactions API) | Yes, with the `mcp_server` tool | Interactions API is generally available since June 2026 | Only through your own app |
| Google Gen AI SDK (Python and JavaScript) | Yes. You pass an MCP `ClientSession` as a tool. | Experimental | Only through your own app |

Notes:

- The Workspace row and the AI Studio row come from search results. I did not open a Google page that says "not supported". Confidence: medium.
- One Gemini API page still says "Gemini 3 does not support remote MCP, this is coming soon." The examples for `mcp_server` use the model `gemini-4-hydrogen`. Test the model before you depend on it.

Sources:

- https://developers.google.com/connected-apps/mcp/dev-mode
- https://developers.google.com/connected-apps/mcp/dev-mode/usage
- https://developers.googleblog.com/an-important-update-transitioning-gemini-cli-to-antigravity-cli/
- https://antigravity.google/docs/mcp/
- https://docs.cloud.google.com/gemini/enterprise/docs/connectors/custom-mcp-server/set-up-custom-mcp-server
- https://support.google.com/g/answer/17106276?hl=en
- https://workspaceupdates.googleblog.com/2026/09/connect-to-more-tools-with-gemini-in-Google-Workspace.html
- https://discuss.ai.google.dev/t/feature-request-native-mcp-client-support-via-sse-http-tunnels-in-google-ai-studio/180380
- https://aistudio.google.com/docs/function-calling
- https://aistudio.google.com/docs/interactions-overview
- https://blog.google/innovation-and-ai/technology/developers-tools/expanding-managed-agents-gemini-api/
- https://www.mintlify.com/googleapis/python-genai/guides/mcp-support

## 5. Question 3: authentication methods for each product

| Product | Documented authentication methods | Not documented |
|---|---|---|
| Gemini app custom app | OAuth authorization code grant with PKCE (S256). Client registration by Dynamic Client Registration (RFC 7591), or a manual client ID and client secret. | No authentication. Static bearer token. API key. |
| Gemini Apps Developer Mode | Dynamic Client Registration, or Manual Client Registration | A "no authentication" mode |
| Gemini CLI | Static headers. OAuth 2.0 with discovery. Google credentials. | |
| Antigravity CLI and app | OAuth 2.0 with PKCE. Static headers. Google credentials. Client lookup sequence: manual client ID, then CIMD, then Dynamic Client Registration. | |
| Gemini Enterprise (Cloud) | No authentication. OAuth 2.0 with client ID and client secret, PKCE optional. Cloud Run IAM. | Static header |
| Gemini Enterprise Business edition | No authentication. OAuth 2.0 with authorization URL, token URL, client ID, client secret and scopes. | Static header |
| Gemini API `mcp_server` tool | `headers`: HTTP headers that the API sends with each request. A bearer token goes there. | An OAuth flow |
| Gen AI SDK with `ClientSession` | Your code opens the MCP session. Your code sets the authentication. | |

Details for the Gemini app, from the Google OAuth 2.1 guide (last update 2026-09-14):

- The grant type is authorization code with PKCE. The challenge method is `S256`.
- Gemini reads the discovery document at `/.well-known/oauth-authorization-server` first. Then it tries `/.well-known/openid-configuration`.
- Gemini uses the first discovery URL that gives a response, also when the response is an error. It does not try the next URL.
- The discovery document must contain `authorization_endpoint`, `token_endpoint` and `response_types_supported` with the value `code`.
- The discovery document must contain `registration_endpoint`, or the user must enter a client ID and client secret.
- The guide says that Gemini needs `registration_endpoint` also when the server supports Client ID Metadata Documents.
- The redirect URIs start with `https://oauth-redirect.googleusercontent.com/r/`.
- A guide from 2026-11-04 shows this redirect URI form for a manual client: `https://oauth-redirect.googleusercontent.com/r/user_bound_custom-mcp-<GOOGLE_USER_ID>-<server host>`.
- Google recommends that the server gives a refresh token and does not rotate it.
- A revocation endpoint is optional.

I did not find a primary source that says a server with no authentication works in the consumer Gemini app. I did not find a primary source that says a static bearer token works there.

Sources:

- https://developers.google.com/connected-apps/mcp/oauth
- https://developers.google.com/connected-apps/mcp/dev-mode/usage
- https://dev.to/gde/supercharging-the-gemini-app-with-custom-mcp-connectors-skills-and-live-github-access-5ccn
- https://antigravity.google/docs/mcp/
- https://docs.cloud.google.com/gemini/enterprise/docs/connectors/custom-mcp-server/set-up-custom-mcp-server
- https://support.google.com/g/answer/17106276?hl=en
- https://aistudio.google.com/docs/function-calling

## 6. Question 4: account type and price for each product

| Product | Account type | Price | Budget flag |
|---|---|---|---|
| Gemini app custom app | Personal Google Account, age 18 or more, in the US | The help page states no subscription. Google AI Pro is 19.99 USD each month. The owner's wife already has it. | No added cost |
| Gemini tasks (the renamed Spark) | Personal Google Account with Google AI Pro or Ultra | Google AI Pro 19.99 USD. Ultra from 99.99 USD each month. | No added cost with the current Pro plan |
| Gemini API | Google account and an API key. The paid tier needs a billing account. | Free tier for some models. Paid prices are in section 8. | Small added cost |
| Gemini CLI | Paid Gemini API key or enterprise license | API token prices | Not for iPhone |
| Antigravity CLI | Google's blog says it is available to everyone. I did not examine its price. | Not examined | Not for iPhone |
| Gemini Enterprise Business edition | Team account with a team administrator | About 21 USD each user each month with an annual term, or about 25 USD monthly. This price comes from third-party pages. | Costs more than "near zero" |
| Gemini Enterprise Standard and Plus | Google Cloud organization | About 30 to 60 USD each user each month. This price comes from third-party pages. | Costs more than "near zero" |

Consumer plan prices on the Google page on 2026-11-14:

- Free: 0 USD.
- Google AI Plus: 4.99 USD each month.
- Google AI Pro: 19.99 USD each month.
- Google AI Ultra: 99.99 USD each month, with a second tier at 199.99 USD.

Third-party guides disagree about the subscription for custom apps. One guide says that only Pro and Ultra accounts can add custom apps. One guide says that Google lists no subscription. The Google help page states no subscription. The owner's wife has Google AI Pro, so each reading permits her account.

Sources:

- https://gemini.google/subscriptions/
- https://support.google.com/gemini/answer/17209137?hl=en
- https://support.google.com/gemini/answer/17094507?hl=en
- https://aistudio.google.com/docs/pricing
- https://vdf.ai/blog/gemini-enterprise-pricing-vs-private-ai/ (third-party price summary)

## 7. Question 8: the owner's statement about the Gemini Pro account

The statement is correct, with one correction. The plan name is "Google AI Pro". The Google help page does not make the Pro plan a condition for custom apps. The conditions are the account type, the country, the age, the language and the Keep Activity setting.

### Exact steps on an iPhone

1. Open Safari. Go to gemini.google.com. Sign in with the personal Google Account.
2. Tap Menu, then Settings, then Connected Apps. If Connected Apps is not there, tap Personal Intelligence first.
3. Under "Custom apps", tap "Add a custom app".
4. Enter the MCP server URL, for example `https://app.scoutguide.net/mcp`.
5. If the server does not support Dynamic Client Registration, tap "Show more" at "Advanced features". Enter the client ID and the client secret.
6. Tap Next. Sign in to Scout on the consent page. Approve the connection.
7. Open the Gemini app on the iPhone. Type `@` and select the Scout app. Ask a question.

A guide from 2026-11-04 shows a second menu path: Settings, then Connectors, then "+ Custom". Google added a "Customize" area on 2026-10-13. The menu path can be different in each account.

### Limits

- The custom app can only be added on the web. The mobile app can use it after that.
- US only. English only. Age 18 or more.
- Personal Google Account only.
- Keep Activity must be on. Google then stores the Gemini chats of that account.
- Gemini asks for a confirmation before each write action.
- Gemini can share chat content and data from other connected apps with the custom app.
- Google publishes no maximum number of custom apps.
- Google publishes no maximum number of tools for a custom app.
- The option can be absent in an account. A third-party guide calls this a rollout boundary.
- The URL must match the server URL exactly, with the path and the final slash. This comes from a third-party guide.

Google also publishes standards for registered connected apps. The Gemini app is the client in both cases, so these standards probably apply to a custom app too. Google does not say this on the custom apps page.

- Transport: Streamable HTTP only. MCP specification 2025-03-26 or higher. The old HTTP with SSE transport is not supported.
- The highest supported MCP version is 2025-11-25.
- A server without sessions is acceptable. It can answer a GET request with HTTP 405.
- `destructiveHint: true` or `openWorldHint: true` causes a confirmation prompt.
- If a tool has no `readOnlyHint`, the client assumes that the tool is destructive.
- `structuredContent` is not supported. Put JSON in the text content.
- Do not return large raw data. Filter or summarize on the server.
- Google publishes the IP ranges that call the server. The server firewall must permit HTTPS on port 443 from these ranges.

Sources:

- https://support.google.com/gemini/answer/17209137?hl=en&co=GENIE.Platform%3DiOS
- https://dev.to/gde/supercharging-the-gemini-app-with-custom-mcp-connectors-skills-and-live-github-access-5ccn
- https://gemini.google/release-notes/
- https://tempreon.com/guides/add-mcp-server-to-gemini
- https://developers.google.com/connected-apps/mcp/server-optimization

## 8. Questions 5 and 6: the fallback on an iPhone

Use the fallback if the custom app option is absent in the account, or if Google changes the conditions.

### The best fallback: a chat screen in the Scout app

- The Scout app shows a chat screen, for example "Ask Scout".
- The Scout backend calls the Gemini API. The API key stays on the server.
- The backend gives Gemini the same Scout tools that the MCP server has.
- The chat screen works in each browser and in each phone app. It has no country limit and no account-type limit from the Gemini app.
- The backend already has an AI service. `services/ai.py` calls the Anthropic API with a key from the encrypted key store. The same pattern works for the Gemini API.

Two ways to connect the tools:

1. Function calling in the backend process. The backend declares the tools to the Gemini API and runs each tool call itself. This is the least complicated way. No public MCP call is necessary.
2. The `mcp_server` tool of the Interactions API. Google's servers call the public Scout MCP URL with a bearer token in `headers`. This works only with Streamable HTTP. Server names must not contain `-`.

Use way 1. The tools and the chat code are in the same process.

### Gemini API prices on 2026-11-14 (paid tier, USD for each 1 million tokens)

| Model | Input | Output | Free tier | Price change |
|---|---|---|---|---|
| Gemini 3.1 Flash-Lite | 0.25 | 1.50 | Yes | None listed |
| Gemini 3.5 Flash-Lite | 0.30 | 2.50 | Yes | None listed |
| Gemini 3.8 Flash | 0.75 | 3.75 | Yes | 1.50 and 7.50 from 2027-01-01 |
| Gemini 4 Hydrogen | 1.50 | 7.50 | Yes | None listed |
| Gemini 4 Argon | 2.00 | 10.00 | No | 4.00 and 20.00 from 2026-12-01 |

Google says "For any new projects, use our latest models: Gemini 4 Hydrogen or 3.5 Flash-Lite."

Google uses free-tier content to improve its products. Google does not use paid-tier content for that.

### Cost estimate for light personal use

All numbers in this subsection are estimates.

Assumptions:

- 10 questions each day. That is 300 questions each month.
- Each question needs 3 model calls: 2 tool rounds and 1 answer.
- Each model call sends about 6,000 input tokens: tool schemas for about 15 tools, system text, chat history and tool results.
- Each question makes about 1,000 output tokens, with thinking tokens.
- Total each month: 5.4 million input tokens and 0.3 million output tokens.

| Model | Estimated cost each month (10 questions each day) | Estimated cost each month (30 questions each day) |
|---|---|---|
| Gemini 3.1 Flash-Lite | 1.80 USD | 5.40 USD |
| Gemini 3.5 Flash-Lite | 2.37 USD | 7.11 USD |
| Gemini 3.8 Flash, until 2026-12-31 | 5.18 USD | 15.53 USD |
| Gemini 3.8 Flash, from 2027-01-01 | 10.35 USD | 31.05 USD |
| Gemini 4 Hydrogen | 10.35 USD | 31.05 USD |
| Gemini 4 Argon, from 2026-12-01 | 27.60 USD | 82.80 USD |

- The free tier can make the cost 0 USD. The free tier has rate limits. I did not find the current limit numbers for these models.
- Context caching can decrease the input cost. I did not include it.
- Recommended model for the fallback: Gemini 3.5 Flash-Lite. Estimated cost: 2 to 7 USD each month.
- Gemini 4 Argon costs more than a small monthly cost for heavy use. Flag: do not use it as the default model.

### Other fallbacks

- The Claude app on the iPhone can use the same MCP server after someone adds the connector on the web. This needs a Claude plan with connector access. Sources disagree about the free Claude plan.
- A home-screen shortcut to the Scout chat screen gives the same result as an app screen.

Sources:

- https://aistudio.google.com/docs/pricing
- https://aistudio.google.com/docs/models
- https://aistudio.google.com/docs/rate-limits
- https://aistudio.google.com/docs/function-calling
- https://claude.com/docs/connectors/faq

## 9. Question 7: Gems, apps and extensions

- Gems: Google removes Gems for personal accounts. On 2026-11-17 Gems become skills and become read only. On 2026-12-17 Google removes Gems from Gemini Apps.
- Skills: "Skills are reusable custom instructions". A skill can work with Connected Apps.
- I did not find a custom tool function or an OpenAPI action function in Gems or in skills.
- Extensions: a third-party page says that Google renamed Gemini extensions to "Connected Apps".
- Connected Apps: Google supplies a list of ready apps. The user can add a custom app with an MCP server URL.
- The only way to give the consumer Gemini app a custom tool is a custom app with an MCP server.
- The Connected Apps Platform lets a developer publish an MCP server for all Gemini users. It needs a domain verification file and a review. Scout does not need it.

A possible addition: a skill with instructions for Scout, for example "use the Scout app for each question about listings in Salt Lake City". A skill is optional. It adds no tool.

Sources:

- https://support.google.com/gemini/answer/18560919?hl=en
- https://support.google.com/gemini/answer/13695044?hl=en
- https://developers.google.com/connected-apps/mcp/server-optimization
- https://www.lilachbullock.com/gemini-connected-apps/ (third-party)

## 10. Options for Scout

| Option | What it is | Monthly cost | Fit |
|---|---|---|---|
| A. Gemini custom app | The Scout MCP server with OAuth, added in the Gemini web app, used in the Gemini iPhone app | 0 USD added. The Google AI Pro plan at 19.99 USD exists already. | Strong |
| B. Chat screen in Scout | The Scout backend calls the Gemini API with the Scout tools | Estimate: 2 to 10 USD. 0 USD on the free tier. | Possible. Use as the fallback. |
| C. Claude app with the same server | The Claude iPhone app uses the Scout connector | 0 to 20 USD. Depends on the Claude plan. | Possible |
| D. Gemini Enterprise Business edition | A team administrator adds the MCP server | About 21 to 25 USD each user. Third-party price. | Weak. Costs more. Pre-GA. Not a personal account. |
| E. Gemini CLI or Antigravity CLI | A terminal client with an MCP configuration | API token cost | Not viable on an iPhone |
| F. Gems or skills with a custom action | A Gem or skill that calls a custom API | Not applicable | Not viable. The function does not exist. |
| G. Public listing on the Connected Apps Platform | Register Scout as a public connected app | 0 USD | Weak. It needs a review. It makes a private app public. |

Comparison for this app:

- Option A gives the owner's wife the Gemini app that she already uses. It adds no cost. It needs OAuth work one time.
- Option A depends on Google's conditions: US, English, personal account, Keep Activity on. The couple is in the US, so the couple satisfies the country condition now.
- Option B does not depend on those conditions. It has a small cost. It does not give Gemini Live voice or the other Gemini app functions.
- The OAuth work for option A also gives Claude a correct connector. The target needs Claude and Gemini on phones. The work is necessary in each case.

## 11. Recommendation (question 9)

### Recommended: option A, one MCP server with OAuth

Design:

1. Keep one public MCP endpoint, for example `https://app.scoutguide.net/mcp`, in the UI and API container.
2. Add an OAuth authorization server to the same backend.
   - Authorization code grant with PKCE (S256).
   - Dynamic Client Registration endpoint.
   - Discovery document at `/.well-known/oauth-authorization-server`.
   - Refresh tokens without rotation.
   - The consent page uses the Scout login. Only the two Scout users can approve.
   - Permit only known redirect URIs: the Google prefix `https://oauth-redirect.googleusercontent.com/r/` and the callback URL that Claude documents.
3. Keep the static bearer token for the Gemini API fallback and for scripts.
4. Make the tool set small and safe.
   - Remove the n8n tools, the web file tools and the secret tools from the public tool list.
   - Add `readOnlyHint: true` to each read tool. Without it, Gemini probably asks for a confirmation on each call.
   - Add `destructiveHint: true` to each write tool.
   - Return JSON as text. Keep each result small.
   - Use a read-only database role for `db_query`.
5. Make sure that Cloudflare does not block Google's calls. Permit the Google IP ranges from the standards page if a Cloudflare bot rule blocks them.
6. The owner's wife adds the server one time in Safari at gemini.google.com. Then she uses the Gemini iPhone app and types `@` to select Scout.

Do this check first, before the OAuth work: the owner's wife opens gemini.google.com, then Settings, then Connected Apps. She confirms that "Custom apps" is there. This check takes about two minutes (estimate).

Second check, optional: add a public MCP server that has OAuth, to confirm that the full flow works in her account.

### Fallback: option B, the chat screen in Scout

- Add an "Ask Scout" chat screen to the new UI.
- The backend calls the Gemini API with function calling and the same tool functions.
- Use Gemini 3.5 Flash-Lite as the default model.
- Estimated cost: 2 to 7 USD each month on the paid tier.
- This fallback works for a Scout user who has no Gemini plan and no Claude plan.
- Only the two Scout users can sign in. This keeps the cost small.

## 12. Open questions

1. Is "Custom apps" visible in the Gemini account of the owner's wife? The option can be absent in an account.
2. Is her account a personal Google Account, and is Keep Activity on? Is she willing to keep it on?
3. Does the consumer Gemini app accept a server with no authentication or with a static bearer token? I did not find the answer.
4. Does a custom app work in Gemini Live voice chats? Google says "Some Connected Apps are available in your Gemini Live chats." It does not name custom apps.
5. What is the maximum number of tools and the maximum result size for a custom app? Google does not publish these numbers.
6. Does a plan below Google AI Pro get custom apps? The help page states no plan. Third-party guides disagree.
7. Which Gemini API models support the `mcp_server` tool? One Google page still excludes Gemini 3.
8. Which OAuth library is best for the rebuild? I did not complete this research. The FastMCP documentation lists an OAuth proxy and a full OAuth server. The same documentation says to avoid a full OAuth server if an external provider can do the task.
9. Can Cloudflare Access be the OAuth server for a server behind Cloudflare Tunnel? The Cloudflare page that I read does not mention Tunnel or Dynamic Client Registration.
10. Does the mount at `/mcp` with `streamable_http_path="/"` cause a redirect between `/mcp` and `/mcp/`? A third-party guide says that the URL must match exactly. Test this.

## 13. Sources

Google help pages:

- https://support.google.com/gemini/answer/17209137?hl=en (custom apps, computer)
- https://support.google.com/gemini/answer/17209137?hl=en&co=GENIE.Platform%3DiOS (custom apps, iPhone)
- https://support.google.com/gemini/answer/17209137?hl=en&co=GENIE.Platform%3DAndroid (custom apps, Android)
- https://support.google.com/gemini/answer/13695044?hl=en (Connected Apps)
- https://support.google.com/gemini/answer/17094507?hl=en (tasks, the renamed Spark)
- https://support.google.com/gemini/answer/18560919?hl=en (Gems to skills)
- https://support.google.com/g/answer/17106276?hl=en (Gemini Enterprise Business edition, custom MCP)
- https://gemini.google/release-notes/
- https://gemini.google/subscriptions/

Google developer documentation:

- https://developers.google.com/connected-apps/mcp/oauth
- https://developers.google.com/connected-apps/mcp/dev-mode
- https://developers.google.com/connected-apps/mcp/dev-mode/usage
- https://developers.google.com/connected-apps/mcp/server-optimization
- https://aistudio.google.com/docs/function-calling
- https://aistudio.google.com/docs/interactions-overview
- https://aistudio.google.com/docs/pricing
- https://aistudio.google.com/docs/models
- https://aistudio.google.com/docs/rate-limits
- https://antigravity.google/docs/mcp/
- https://docs.cloud.google.com/gemini/enterprise/docs/connectors/custom-mcp-server/set-up-custom-mcp-server

Google blogs:

- https://developers.googleblog.com/an-important-update-transitioning-gemini-cli-to-antigravity-cli/
- https://blog.google/innovation-and-ai/technology/developers-tools/expanding-managed-agents-gemini-api/
- https://cloud.google.com/blog/topics/developers-practitioners/devs-guide-to-mcp-apps-in-gemini
- https://workspaceupdates.googleblog.com/2026/09/connect-to-more-tools-with-gemini-in-Google-Workspace.html (from search results, not opened)

Third-party pages that I opened (lower confidence):

- https://9to5google.com/2026/06/30/gemini-spark-apps-more/
- https://dev.to/gde/supercharging-the-gemini-app-with-custom-mcp-connectors-skills-and-live-github-access-5ccn
- https://tempreon.com/guides/add-mcp-server-to-gemini
- https://tactiq.io/learn/google-gemini-mcp-support
- https://www.usecarly.com/blog/gemini-mcp/
- https://www.3daistudio.com/3d-generator-ai-comparison-alternatives-guide/gemini-mcp
- https://docstash.ai/blog/gemini-custom-mcp-connectors
- https://gofastmcp.com/servers/auth/authentication
- https://developers.cloudflare.com/cloudflare-one/access-controls/ai-controls/saas-mcp/

Pages from search results that I did not open (lowest confidence):

- https://vdf.ai/blog/gemini-enterprise-pricing-vs-private-ai/
- https://github.com/google-antigravity/antigravity-cli/issues/25
- https://discuss.ai.google.dev/t/feature-request-native-mcp-client-support-via-sse-http-tunnels-in-google-ai-studio/180380
- https://www.mintlify.com/googleapis/python-genai/guides/mcp-support
- https://www.lilachbullock.com/gemini-connected-apps/
- https://claude.com/docs/connectors/faq

## Verification

Verification date: 2026-11-14.
A second agent did this check. Its task was to prove each claim wrong.

### Method and limits

- I opened each primary source again. I did not use the report text as evidence.
- The web search budget of this session was at zero. No new search was possible. I used direct page reads only.
- I read `scout/backend/app/mcp_server.py`, `scout/backend/app/main.py` and `scout/backend/requirements.txt` for claim 4.
- I read third-party guides to find statements that disagree with the claims.
- I did not test the Gemini app.
- The Claude connector pages gave HTTP 404. The Claude callback URL and the Claude plan rules are not verified here.

### Verdicts

| # | Claim (short form) | Verdict | Evidence URL |
|---|---|---|---|
| 1 | The consumer Gemini app can add a custom app by MCP server URL. Conditions: age 18 or more, US, personal account, Keep Activity on, English. No subscription tier on the page. | Confirmed | https://support.google.com/gemini/answer/17209137?hl=en |
| 2 | A custom app can only be connected in the Gemini web app. After that, the mobile app and the web app can use it. On an iPhone, the user adds it at gemini.google.com. | Confirmed | https://support.google.com/gemini/answer/17209137?hl=en&co=GENIE.Platform%3DiOS |
| 3 | Gemini documents OAuth for MCP servers: authorization code with PKCE (S256), discovery, `registration_endpoint` or manual client credentials, Google redirect prefix. No documented no-authentication mode or static token. | Corrected | https://developers.google.com/connected-apps/mcp/oauth |
| 4 | The current Scout MCP server uses a static bearer token, has no OAuth endpoints, registers 34 tools without annotations, and uses Streamable HTTP at `/mcp` with `mcp==1.30.0`. | Confirmed | https://developers.google.com/connected-apps/mcp/dev-mode/usage |
| 5 | Google's standards need Streamable HTTP, support MCP to version 2025-11-25, do not support `structuredContent`, and assume a destructive tool if `readOnlyHint` is absent. The page does not name custom apps. | Confirmed | https://developers.google.com/connected-apps/mcp/server-optimization |
| 6 | Gems permit no custom tool or OpenAPI action. Gems become read-only skills on 2026-11-17. Google removes Gems on 2026-12-17. Skills can work with Connected Apps. | Confirmed | https://support.google.com/gemini/answer/18560919?hl=en |
| 7 | Gemini API prices and the monthly cost estimate of 2.40 USD to 10.35 USD. | Confirmed | https://aistudio.google.com/docs/pricing |
| 8 | The Interactions API has an `mcp_server` tool with `name`, `url`, `headers` and `allowed_tools`. Streamable HTTP only. One Google page says that Gemini 3 does not support remote MCP. | Confirmed | https://aistudio.google.com/docs/function-calling |
| 9 | Gemini CLI stopped service for Google AI Pro, Ultra and free individual accounts on 2026-06-18. Antigravity CLI replaces it. | Confirmed | https://developers.googleblog.com/an-important-update-transitioning-gemini-cli-to-antigravity-cli/ |
| 10 | Tasks need Google AI Pro or Ultra. Google AI Pro is 19.99 USD each month in the US. | Confirmed, with one conflict between two Google pages | https://support.google.com/gemini/answer/17094507?hl=en |

### Details for each claim

Claim 1, confirmed.

- The computer page and the iPhone page list the same conditions: age 18 or more and in the US, a personal Google Account, Keep Activity on, English only.
- The two pages do not name a subscription tier.
- The Connected Apps page (https://support.google.com/gemini/answer/13695044?hl=en) also names no tier for custom apps.
- One third-party page from 2026-08-27 says that custom apps need Spark and a Pro or Ultra plan (https://www.usecarly.com/blog/gemini-mcp/). That page is older than the current Google page.
- A third-party page with a check date of 2026-10-01 says that Google's page lists no subscription (https://tempreon.com/guides/add-mcp-server-to-gemini).
- The owner's wife has Google AI Pro. Each reading permits her account.
- A third-party page from 2026-10-22 says that Google continues the rollout (https://docstash.ai/blog/gemini-custom-mcp-connectors). The option can be absent in an account.

Claim 2, confirmed.

- The iPhone page tells the user to go to gemini.google.com on the phone or tablet.
- The page says that the connection is only possible in the web app.
- The page says that a connected custom app is available in the Gemini mobile app and in the web app.

Claim 3, corrected. The primary facts are correct. Four details are different or absent.

- The OAuth guide is for the Connected Apps Platform. It names the Gemini MCP console and the Play Console. It does not name custom apps.
- For custom apps, the help page confirms only this: a server without Dynamic Client Registration needs credentials in "Advanced features". The other OAuth rules probably apply, but Google does not say so.
- The guide says that PKCE is mandatory for OAuth 2.1 and optional for OAuth 2.0. `S256` is in the example metadata.
- The guide lists six redirect URI patterns, not one. The patterns are `/r/*` and `/a/*` on each of these hosts:
  - `oauth-redirect.googleusercontent.com`
  - `oauth-redirect-sandbox.googleusercontent.com`
  - `oauth-redirect-test.googleusercontent.com`
- A third-party guide from 2026-11-04 shows a custom app redirect URI on the first host with the `/r/` path (https://dev.to/gde/supercharging-the-gemini-app-with-custom-mcp-connectors-skills-and-live-github-access-5ccn).
- The guide does not mention RFC 9728, protected resource metadata or the `WWW-Authenticate` header. It does not say how Gemini finds the authorization server from an MCP server URL.
- The guide and the Developer Mode page do not mention a no-authentication mode, an API key or a static bearer token. This part of the claim is confirmed.

Claim 4, confirmed from the code.

- `mcp_server.py` has 34 `@mcp.tool()` decorators. No decorator has an argument. No tool has annotations.
- Seven of the 34 tools control n8n.
- `_BearerAuth` (lines 361 to 384) needs a bearer API token with the `mcp` scope. Its HTTP 401 response has no `WWW-Authenticate` header.
- `main.py` line 127 mounts the server at `/mcp`.
- `requirements.txt` pins `mcp==1.30.0`.
- A text search of `scout/backend/app` finds no `oauth`, `well-known`, `registration_endpoint` or `code_challenge` text.
- The Developer Mode page shows two client modes only: Dynamic Client Registration and Manual Client Registration.

Claim 5, confirmed.

- The page says that the platform supports only Streamable HTTP and not the old HTTP with SSE transport.
- "2025-03-26 and higher" is the version of the Streamable HTTP transport specification. The highest supported MCP version is 2025-11-25.
- The page says that `structuredContent` is not supported at this time.
- The page says that a client assumes `readOnlyHint: false` and `destructiveHint: true` if `readOnlyHint` is absent.
- The page names `destructiveHint: true` and `openWorldHint: true` as the flags that cause a confirmation prompt.
- The page does not name custom apps. The "probably" in the claim is correct.

Claim 6, confirmed.

- The two dates apply to personal accounts of users who are 18 or older.
- Workspace business, enterprise and non-profit accounts change in March 2027. Education accounts change in June 2027.
- The page does not mention a custom tool or an OpenAPI action for Gems or for skills. This is evidence by absence.

Claim 7, confirmed.

- The price page shows the same prices and the same price change dates.
- The arithmetic is correct: 5.4 × 0.30 + 0.3 × 2.50 = 2.37 USD, and 5.4 × 1.50 + 0.3 × 7.50 = 10.35 USD.
- The price page also lists Gemini 4 Carbon and Gemini 3.6 Flash. The report table does not list them. This has no effect on the estimate.
- The sentence about new projects is on the models page (https://aistudio.google.com/docs/models), not on the price page.

Claim 8, confirmed.

- The function calling page lists the fields `type` (necessary), `name`, `url`, `headers` and `allowed_tools`.
- The page says that remote MCP works only with Streamable HTTP servers.
- The statement about Gemini 3 is on a different page, in the Limitations section: https://aistudio.google.com/docs/interactions-overview
- The examples use `gemini-4-hydrogen`.

Claim 9, confirmed.

- The post date is 2026-05-19.
- Gemini CLI stays available with paid Gemini API keys, with Gemini Enterprise Agent Platform API keys, and with a Gemini Code Assist Standard or Enterprise license.

Claim 10, confirmed, with one conflict.

- The tasks help page lists a Google AI Pro or Ultra subscription as a condition.
- The subscriptions page gives 19.99 USD each month for Google AI Pro (https://gemini.google/subscriptions/).
- The subscriptions page lists "Tasks in Gemini" only for Ultra, as first access in some countries. The two Google pages do not agree.
- This conflict has no effect on option A. A custom app works in chats, and the custom apps page names no tier.

### Effect on the recommendation

Option A stays correct. No verdict removes a necessary condition. Make these changes to the design.

1. Add protected resource metadata. The MCP specification 2025-11-25 says that an MCP server must implement RFC 9728 and that a client must use it to find the authorization server.
   - Serve `/.well-known/oauth-protected-resource/mcp` at the host root.
   - Return `WWW-Authenticate: Bearer resource_metadata="..."` with each HTTP 401 from `/mcp`.
   - Keep `/.well-known/oauth-authorization-server` at the host root. Google's guide names only this document.
   - Google does not say which sequence the custom app flow uses. Serve the two documents.
   - Source: https://modelcontextprotocol.io/specification/2025-11-25/basic/authorization
2. Put the OAuth routes on the root application, not below the `/mcp` mount. The login gate in `main.py` (lines 97 to 107) must permit these paths without a session.
3. An added OAuth library is probably not necessary. The `v1.x` branch of the MCP Python SDK has `create_auth_routes` and `create_protected_resource_routes`. Scout must supply the storage and the consent page. I read the branch file, not the 1.30.0 tag.
   - Source: https://github.com/modelcontextprotocol/python-sdk/blob/v1.x/src/mcp/server/auth/routes.py
4. Redirect URI allowlist: permit `/r/` and `/a/` on `oauth-redirect.googleusercontent.com`. Add the sandbox host or the test host only if a test shows that Gemini uses it. This is a recommendation, not a Google rule.
5. Refresh tokens: Google recommends no rotation. The MCP specification says that an authorization server must rotate refresh tokens for public clients. Do not rotate for a client with a Google redirect URI. Rotation for the Claude client is acceptable.
6. Cloudflare: a WAF custom rule cannot skip Bot Fight Mode. If Bot Fight Mode blocks Google's calls, set it to off for the zone or add IP Access rules for the Google IP ranges.
   - Source: https://developers.cloudflare.com/bots/get-started/bot-fight-mode/
7. Keep the first check. Add one item: the menu path can be Settings, then Connectors, then "+ Custom".

Added cost stays 0 USD each month.

### Items that are not verified

- The Gemini app flow with a real server. No test was possible.
- That Google's OAuth guide and standards page apply to custom apps. Google does not say this.
- That a server with no authentication or a static bearer token fails in the consumer app. No source gives the answer.
- The Claude callback URL, the Claude registration method and the Claude plan rules. The Claude pages gave HTTP 404.
- That the `mcp==1.30.0` tag has the same route builders as the `v1.x` branch.
