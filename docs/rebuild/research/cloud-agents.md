# Research: cloud agents on the Claude plan that use the Scout MCP server

Date: 2026-11-14.
Topic: two AI agents for Scout Guide. Both agents use the Scout MCP server and run in the cloud.

- **Favorite research agent.** It starts when the couple marks a listing as a favorite. Opus reviews the listing and the photos.
- **Candidate search agent.** It finds new listings that match the couple's criteria. It checks the photos for criteria that the data fields do not have, for example "big windows in the living room" or "mountain views".

Method:

- I read `docs/rebuild/research/mcp-claude.md`, `docs/rebuild/design/proposal-data-first.md` and `docs/rebuild/research/realtyapi-test.md`. This report does not repeat their facts.
- I read the vendor documentation of Anthropic and Google. Each important fact has a source URL.
- I calculated the rate of new listings from the raw RealtyAPI test files in the session scratchpad. I sent no request to a listing portal or to its image host.
- Each number with the word "estimate" is not a measured value.

## 1. Summary

1. **Claude Code cloud scheduled tasks** (the earlier name is "routines") are the only Anthropic product that runs an agent in the cloud on the Claude plan, with a schedule and with an HTTP trigger. They use the plan's usage limits. They need no API payment.
2. A scheduled task can use the Scout MCP server as a claude.ai custom connector. Anthropic's proxy authenticates with the OAuth grant that the owner made on claude.ai. The session can select Opus, Sonnet or Haiku.
3. The Scout backend can start a run with `POST https://api.anthropic.com/v1/claude_code/routines/{id}/fire` and a per-task bearer token. The limit is 30 fires each hour for each task and 100 each hour for each account.
4. A cloud session can download photos from `ssl.cdn-redfin.com` if the owner adds that domain to the environment allowlist. The request then leaves from Anthropic's cloud through Anthropic's proxy, not from the home IP address. The Read tool shows a downloaded image to the model.
5. **New fact that changes the cost answer:** the Ultra plan includes 200 USD of Claude API credits each month. The credits cover the Messages API, the Batch API, Managed Agents and the Agent SDK. When the credits end and the linked organization has no other credits, API requests stop. Anthropic never charges the plan. Thus a pay-per-token design can also cost 0 USD in addition to the plan.
6. Cost of one listing with 28 photos on the Batch API (estimate): Opus 5.5 about 0.05 USD, Sonnet 5.5 about 0.024 USD, Haiku 5.5 about 0.001 USD. Section 8 has the assumptions.
7. New listings in the three areas: about 76 to 84 each day (lower bound, from the test data). Section 3 has the method.
8. The Gemini API free tier is not a good fit. Google can use free-tier content to improve its products, and human reviewers can read it. Google publishes no free-tier rate limits on its documentation page.
9. **Recommendation:** run both agents as Claude Code cloud scheduled tasks on the Ultra plan. Use Opus for decisions and Haiku subagents for photo screening. **Fallback:** Managed Agents sessions and Message Batches that the Scout backend starts, paid from the 200 USD monthly Ultra API credit.

## 2. Answers in short

| Question | Short answer |
|---|---|
| Can a cloud agent run on the Claude plan? | Yes. Claude Code cloud scheduled tasks and cloud sessions use the plan. Managed Agents, the Batch API and the Agent SDK with an API key use API billing, which the Ultra monthly API credit covers. |
| Can it use the Scout MCP server? | Yes. Scheduled tasks use claude.ai connectors (OAuth). Managed Agents use vault credentials (`mcp_oauth` or `static_bearer`). |
| Can the Scout backend start a run? | Yes. Scheduled task: the `/fire` endpoint. Managed Agents: `sessions.create` with an API key. |
| Can the run use Opus, Sonnet or Haiku? | Yes, on each product. Do not select Fable. |
| Which plan limit does a scheduled task use? | The weekly limit for all models. Fable has a separate share. Opus, Sonnet and Haiku do not use the Fable share. |
| Can the sandbox download a photo from `ssl.cdn-redfin.com`? | Yes, after the owner adds the domain to the environment. I did not test it, because of the network rule. |
| Can the model see the photo? | Yes. The Read tool returns PNG, JPEG, GIF and WebP as visual content. An MCP tool image result is also visible to the model. |
| Gemini free tier? | Possible for tests only. Free-tier data is used to improve Google products. |

## 3. Facts about the listing volume (from the RealtyAPI test)

Source: the raw files of `docs/rebuild/research/realtyapi-test.md` section 11. Reference date 2026-11-14. I counted unique `propertyId` values by `daysOnMarket.listingAddedDate`.

| Area | Listings in the result | Added in the last 7 days | Added in the last 30 days | Each day (30-day average) |
|---|---|---|---|---|
| Salt Lake County | 5,702 | 295 | 1,189 | 39.6 |
| Lehi | 653 | 42 | 177 | 5.9 |
| Ada County | 4,591 | 251 | 1,080 | 36.0 |
| **Total** | **10,946** | **588** | **2,446** | **81.5** |

- MLS listings only (`listingType = 1`, builder plans removed): 76.0 each day.
- These are lower bounds. The test read only active, coming-soon and pending listings. A listing that sold or left the market in the 30 days is not in the count.
- Weekends are lower. The days 6 and 13 days before the test had 10 and 11 new MLS listings. Week days had 60 to 130.
- Photos for each MLS listing: median 29, mean 30.4, 90th percentile 50.
- Medium photo size from the test: 640 x 460 pixels. The large photo size was not measured.

Effect: the candidate agent sees about 2,300 to 2,500 new listings each month (estimate). A code filter on the couple's criteria (price, beds, area) removes most of them before an AI reads a photo. The filter rate depends on the criteria. A filter that keeps 10 to 25 percent gives about 8 to 20 listings each day (estimate).

## 4. Question 1: products, plans and plan rules

| Product | Where it runs | Plans | Billing | Source |
|---|---|---|---|---|
| Claude Code cloud scheduled task (was "routine") | Anthropic cloud VM | Pro, Max, Ultra, Team, Enterprise | Plan usage. "Scheduled tasks draw down subscription usage the same way interactive sessions do." | https://code.claude.com/docs/en/routines.md |
| Claude Code on the web (cloud session) | Anthropic cloud VM | Pro, Max, Ultra, Team. Enterprise with premium seats. | Plan usage. "There's no separate charge for the cloud VM." | https://code.claude.com/docs/en/claude-code-on-the-web.md |
| Cowork scheduled task in the Claude app | Remote (cloud), unless it needs local files | All paid plans | Plan usage (the article does not state the limit) | https://support.claude.com/en/articles/13854387-schedule-recurring-tasks-in-cowork |
| Claude Agent SDK | The owner's own host (Unraid) | Any, with an API key | API billing. The Ultra monthly API credit covers it. | https://code.claude.com/docs/en/agent-sdk/overview.md and https://support.claude.com/en/articles/17154008-monthly-api-credits-for-max-ultra-and-team-plans |
| Claude Managed Agents | Anthropic cloud sandbox | Claude API (Console organization) | Tokens at API prices plus 0.08 USD for each session-hour. The Ultra monthly API credit covers it. | https://platform.claude.com/docs/en/about-claude/pricing.md |
| Messages API and Batch API | Called from the Scout worker | Claude API | Tokens. Batch is 50 percent less. The Ultra monthly API credit covers it. | https://platform.claude.com/docs/en/build-with-claude/batch-processing.md |

Plan rules that matter:

1. Ultra "has a weekly usage limit that applies across all models, and a separate weekly limit for Fable". Verified Ultra accounts have no five-hour limit. Source: https://support.claude.com/en/articles/17728952
2. Fable can use up to 50 percent of the weekly limit. "Your use of other models draws from the same usage limits." Source: https://support.claude.com/en/articles/15424964-claude-fable-models-on-your-plan
3. Cloud sessions "share rate limits with all other Claude and Claude Code usage within your account". Source: https://code.claude.com/docs/en/claude-code-on-the-web.md
4. A scheduled task at the usage limit stops, unless usage credits (metered overage) are on. Keep usage credits off to keep the cost at zero. Source: https://code.claude.com/docs/en/routines.md
5. Scheduled tasks are a research preview. "Behavior, limits, and the API surface may change." Source: same page.
6. Agent SDK: "Unless previously approved, Anthropic does not allow third party developers to offer claude.ai login or rate limits for their products, including agents built on the Claude Agent SDK." The page tells developers to use API key authentication. Source: https://code.claude.com/docs/en/agent-sdk/overview.md
7. Ultra API credit: 200 USD each billing cycle. The owner links one Console organization at claude.ai Settings > Billing. The credits do not roll over. Interactive Claude Code is not covered. `claude -p` with an API key of the linked organization is covered. The subscriber must be on the plan for seven days before the claim. Source: https://support.claude.com/en/articles/17154008-monthly-api-credits-for-max-ultra-and-team-plans
8. When the credit ends and the organization has no purchased credits and no auto-reload, "API requests stop until the next monthly credits arrive. Usage is never charged to your Claude plan." Source: same article.

Measured state on 2026-11-14 (from the owner): all-models limit at 39 percent, Fable limit at 76 percent. The agents must not use Fable.

## 5. Question 2: authentication to the Scout MCP server

### Cloud scheduled task and cloud session

- Scheduled tasks use "the claude.ai integrations on your account". All connectors are included by default. Remove the ones that the task does not need. Source: https://code.claude.com/docs/en/routines.md
- In a cloud session, "the session's proxy authenticates to the connector with the authorization you granted in claude.ai". Claude Code runs no sign-in flow there. Source: https://code.claude.com/docs/en/mcp.md
- Connector traffic goes through Anthropic's servers. The connector host needs no allowlist entry. Source: https://code.claude.com/docs/en/cloud-environments.md
- The Scout OAuth server of `mcp-claude.md` section 8 therefore works without change. Anthropic's outbound IP ranges must pass the Cloudflare rules, as `mcp-claude.md` section 9 says.
- A committed `.mcp.json` in the task's repository is a second method. It can carry a static header. I did not find how a cloud session stores such a secret safely. Prefer the connector.

Identity problem and fix:

- A connector belongs to one claude.ai account. A task of the owner calls Scout as the owner's Scout user, who is the admin.
- Fix (design proposal): add a second MCP path, for example `https://app.scoutguide.net/mcp/agent`, with its own protected resource metadata. The owner adds it as a second custom connector and signs in as a new Scout user `agent`. The `agent` role can read listings and write only agent results. It cannot change notes, favorites or settings.
- Each agent write then has the actor `ai:<agent user id>:claude-task`. The audit design of `proposal-data-first.md` section 3.7 applies unchanged.

### Managed Agents

- MCP credentials are `mcp_oauth` or `static_bearer`, stored in a vault and keyed by `mcp_server_url`. Anthropic injects the token when the agent connects. Anthropic refreshes an `mcp_oauth` token if the credential has a `refresh` block. Source: https://platform.claude.com/docs/en/managed-agents/vaults.md
- For Scout, `static_bearer` with a Scout API token of the `agent` user is the simplest. The existing hashed token scheme (`services/auth.py`) can issue it.

### Agent SDK

- A remote HTTP server takes `--header "Authorization: Bearer ..."` or OAuth. "A `claude -p` or Agent SDK run has no `/mcp` panel, so Claude Code can't run the OAuth flow there." Source: https://code.claude.com/docs/en/mcp.md

### Messages API and Batch API

- The worker can send tools itself. It does not need MCP. The MCP connector of the API (`mcp_servers` with `mcp_toolset`, beta `mcp-client-2025-11-20`) is also possible. I did not check if the Batch API accepts it.

## 6. Question 3: start a run from the Scout backend

### Scheduled task API trigger

| Item | Value |
|---|---|
| Endpoint | `POST https://api.anthropic.com/v1/claude_code/routines/{routine_id}/fire`. The ID starts with `trig_`. |
| Authentication | `Authorization: Bearer sk-ant-oat01-...`. One token for one task. It gives no read access. The token is shown one time. |
| Headers | `anthropic-version` is necessary (for example `2026-10-21`). The `experimental-cc-routine-2026-04-01` beta header is accepted, with or without. |
| Body | Optional `text`, a free string of up to 65,536 characters. |
| Response | `200` with `claude_code_session_id` and `claude_code_session_url`. The call does not wait for the run. |
| Limits | 30 fires each hour for each task (shared with "Run now"). 100 API fires each hour for each account. A `429` has a `Retry-After` header. |
| Idempotency | None. A retry creates a second session. |
| Errors | `400` also when the task is paused. `503` when overloaded. |

Source: https://platform.claude.com/docs/en/api/claude-code/routines-fire

Prompt rule: the `text` arrives inside a `<routine-fire-payload>` block that marks it as untrusted. The saved prompt must tell Claude to read the job ID from that block. Source: https://code.claude.com/docs/en/routines.md

Effect for Scout: send only a job ID in `text`. Never send listing remarks or other external text in the payload.

### Managed Agents

- The backend calls `sessions.create` with an API key. Limits: 300 create requests each minute for each organization. Inference also uses the normal token rate limits. Source: https://platform.claude.com/docs/en/managed-agents/overview.md (rate limit table in the API reference)
- Scheduled deployments run a cron schedule with minute granularity. The start time has jitter of up to 15 percent of the interval, at most 9 minutes. A manual run is `POST /v1/deployments/{id}/run`. Source: https://platform.claude.com/docs/en/managed-agents/overview.md
- Anthropic sends webhooks for session state. Scout would need a public webhook route.

### Queue design (necessary for all products)

The fire call can fail, the hourly limit can stop it, and a run can stop at the plan limit. A queue in Postgres makes the trigger safe. Design proposal:

1. Table `jobs.agent_job`: id, kind (`favorite_research`, `candidate_screen`), listing id, requested by, state (`queued`, `claimed`, `done`, `failed`), attempt count, claimed at, finished at, session URL, error.
2. When a person marks a favorite, the app writes one `queued` row. A unique index on (kind, listing id) for open rows stops duplicates.
3. The worker calls `/fire` with `text` = the job ID. On `429` or `503` the row stays `queued`.
4. The task also has an hourly schedule trigger. Each run first calls the MCP tool `claim_agent_job`. That tool returns queued jobs and sets `claimed`. Thus a missed fire waits at most about one hour.
5. A job that stays `claimed` for 2 hours (design value) returns to `queued`. After 3 attempts it is `failed`, and the owner gets a notification.

New MCP tools for the `agent` path (design proposal):

| Tool | Function | Hint |
|---|---|---|
| `claim_agent_job` | Return up to N queued jobs of one kind and claim them. | `destructiveHint: false` |
| `get_listing_for_review` | All listing fields, detail data, history, context, the couple's criteria and the photo URLs. | `readOnlyHint: true` |
| `save_listing_review` | Store the findings, each with a photo index and a confidence. Close the job. | `destructiveHint: false` |
| `list_candidate_pool` | New listings that passed the code filter and have no review. | `readOnlyHint: true` |
| `save_candidate` | Store a candidate with the matched photo criteria and the evidence photos. | `destructiveHint: false` |

The MCP server never fetches a photo. It returns photo URLs only. The cloud session downloads the photos. This keeps photo traffic away from the home IP address.

## 7. Question 4: models and limits

| Product | Model choice | Limit that the run uses |
|---|---|---|
| Cloud scheduled task | A model selector in the task, with an effort level. Subagents can use a different model through the Agent tool `model` field. Source: https://code.claude.com/docs/en/routines.md and https://code.claude.com/docs/en/model-config.md | The plan's weekly all-models limit. Fable also uses the Fable share. |
| Cloud session | `/model opus`, `/model sonnet`, `/model haiku`. The aliases map to Opus 5.5, Sonnet 5.5 and Haiku 5.5. | Same as above. |
| Cowork scheduled task | "The model you want to use (optional)." | Plan usage. The article does not say which limit. |
| Managed Agents | The agent's `model` field. Any current model. | API credits. No plan limit. |
| Messages and Batch API | The `model` field. | API credits. |
| Agent SDK with an API key | The `model` option. | API credits. |

Facts from the model configuration page: the `opus` alias maps to Opus 5.5, `sonnet` to Sonnet 5.5, `haiku` to Haiku 5.5 on the Anthropic API. No Fable model is a default. Source: https://code.claude.com/docs/en/model-config.md

I did not find how many tokens equal one percent of the Ultra weekly limit. The plan cost of one run is therefore unknown. Section 11 gives a measurement step.

## 8. Question 5: network, photos and images

### Cloud scheduled task and cloud session

| Fact | Source |
|---|---|
| Each session gets a fresh Ubuntu 24.04 VM, about 4 vCPUs, 16 GB RAM, 30 GB disk. | https://code.claude.com/docs/en/cloud-environments.md |
| Network levels: None, Limited (default allowlist plus listed domains), Full (any domain). | same |
| The owner can add domains in "Allowed domains". `*.` matches subdomains. | same |
| All outbound traffic passes Anthropic's security proxy, "for security and abuse prevention". | same |
| Network secrets: Anthropic's proxy adds an API key to requests for listed hosts. The key stays outside the VM. | same |
| Read tool: "PNG, JPEG, GIF, and WebP files are returned as visual content that Claude can see." Large images are resized. | https://code.claude.com/docs/en/tools-reference.md |
| MCP tool images: "When an MCP tool returns a PNG, JPEG, GIF, or WebP image, Claude sees the image inline in the conversation." | https://code.claude.com/docs/en/mcp.md |
| MCP output limit: warning at 10,000 tokens, limit 25,000 tokens by default (`MAX_MCP_OUTPUT_TOKENS`). Image results stay under the token limit. | same |

Answer: yes. Create a Scout environment with **Limited** access and the domain `ssl.cdn-redfin.com`. The session downloads photos with `curl` and reads them. The request leaves from Anthropic's proxy.

Not verified:

- I did not test if `ssl.cdn-redfin.com` accepts requests from Anthropic's proxy. The network rule of this run does not permit a test from this computer. The first real run is the test.
- I did not find the egress IP ranges of cloud sessions.
- I did not verify that an image from a claude.ai connector reaches the model in a cloud session. The `mcp.md` statement is general. The design above does not need it, because the session downloads the photos itself.

### Managed Agents

- Networking `unrestricted` or `limited` with `allowed_hosts`. Under `limited`, `allow_mcp_servers: true` permits the MCP host. The built-in `read` tool reads "text, images, PDFs, and Jupyter notebooks". Source: https://platform.claude.com/docs/en/managed-agents/environments.md and https://platform.claude.com/docs/en/managed-agents/tools.md

### Messages API and Batch API

- An image block can have a `url` source. Anthropic then fetches the image, not the caller. I did not find a page that names the fetch origin. This is an inference from the request format. Source: https://platform.claude.com/docs/en/build-with-claude/vision.md
- Batches support vision. Source: https://platform.claude.com/docs/en/build-with-claude/batch-processing.md
- Limits: 600 images for each request on current models. Above 20 images, each image must be 3,000 px or less on each side. 10 MB for each image. 128 MB for each request. Source: https://platform.claude.com/docs/en/build-with-claude/vision.md
- Image tokens: `ceil(width / 28) x ceil(height / 28)`. Opus 5.5, Sonnet 5.5 and Haiku 5.5 are in the high-resolution tier (long edge 2,576 px, at most 4,784 tokens). Source: same page.
- A 640 x 460 photo costs 23 x 17 = 391 tokens.

### Agent SDK on the Unraid server

- The SDK runs on the owner's host. A photo download from there uses the home IP address. 28 photos for each of 80 listings each day is about 2,200 image requests each day (estimate). The constraints forbid that volume. Use the SDK only with `url` image sources, or not at all.

## 9. Question 6: limits

| Limit | Cloud scheduled task | Managed Agents |
|---|---|---|
| Shortest schedule interval | 1 hour. "Expressions that run more often than once per hour are rejected." | 1 minute (cron) |
| Scheduled runs | 100 each hour for each account. Over the limit, the run waits. | Up to 1,000 deployments for each organization |
| Manual and API starts | 30 each hour for each task. 100 API fires each hour for each account. No overage. | 300 session creates each minute |
| Concurrent runs | An organization limit on cloud sessions "running at once" exists. I did not find the number. | Environments: 5 concurrent operations. I did not find a session concurrency number. |
| Run length | No session time limit found. A foreground command waits 2 minutes by default, up to 10 minutes. A command in the background can run 30 more minutes. An idle VM pauses after a few minutes. | No limit found. Runtime costs 0.08 USD each hour. |
| Daily cap | None found, except the plan usage limit | None found, except the credit balance and an optional session budget |
| GitHub | The task needs GitHub access when it has a repository. A missing GitHub connection stops runs. After 72 hours the task turns off. | Not needed |

Sources: https://code.claude.com/docs/en/routines.md, https://code.claude.com/docs/en/cloud-environments.md, https://platform.claude.com/docs/en/api/claude-code/routines-fire, https://platform.claude.com/docs/en/managed-agents/overview.md

A repository is probably necessary for a Claude Code task. The dialog makes a "Claude Code task" when the owner selects a repository or adds an API trigger. The environment selector appears after the repository selection. Recommendation: make one small private GitHub repository `scout-agents`. It holds the two prompts, the subagent definitions and a skill for photo review. It holds no listing data and no secret.

## 10. Question 7: pay-per-token design with the Claude API

Design: the Scout worker sends one Messages request for each listing to the Batch API. The images use `url` sources. Prompt caching holds the fixed instructions and the couple's criteria.

Prices (USD for each million tokens), from https://platform.claude.com/docs/en/about-claude/pricing.md:

| Model | Input | Output | Batch input | Batch output | Cache hit |
|---|---|---|---|---|---|
| Opus 5.5 | 4 | 20 | 2 | 10 | 0.20 |
| Sonnet 5.5 | 2 | 10 | 1 | 5 | 0.10 |
| Haiku 5.5 (prompt up to 100,000 tokens) | 0.10 | 0.50 | 0.05 | 0.25 | 0.01 |

Assumptions (estimates):

- 28 photos. Medium photo 640 x 460 = 391 tokens (measured size). Large photo assumed 1024 x 768 = 1,036 tokens (size not measured).
- 3,000 text input tokens (instructions, criteria, listing fields).
- Output with thinking: 2,000 tokens for Opus and Sonnet, 1,000 for Haiku. Opus 5.5 cannot turn thinking off. Use effort `low`.

Cost for one listing (estimate):

| Model | Medium photos, standard | Medium photos, Batch | Large photos, standard | Large photos, Batch |
|---|---|---|---|---|
| Opus 5.5 | 0.096 USD | 0.048 USD | 0.168 USD | 0.084 USD |
| Sonnet 5.5 | 0.048 USD | 0.024 USD | 0.084 USD | 0.042 USD |
| Haiku 5.5 | 0.0019 USD | 0.0010 USD | 0.0037 USD | 0.0019 USD |

Prompt caching saves little here. Only about 2,000 to 3,000 tokens are the same for each listing. Batch and cache discounts stack, but batch cache hits are "best-effort".

Monthly cost (estimate):

| Use | Volume | Model | Cost each month |
|---|---|---|---|
| Screen all new listings | about 2,400 | Haiku, Batch, medium | about 2.40 USD |
| Screen filtered new listings | 300 to 600 | Sonnet, Batch, medium | about 7 to 15 USD |
| Second look at top candidates | 60 to 150 | Opus, Batch, large | about 5 to 13 USD |
| Favorite deep research (with web research) | 5 to 20 | Opus, standard | about 5 to 40 USD. Each run is 0.50 to 2 USD (estimate). |
| One-time backlog screen | 10,946 | Haiku, Batch, medium | about 11 USD one time |

**Flag:** this design uses the Claude API. Its cost is about 20 to 70 USD each month (estimate). The Ultra monthly API credit of 200 USD covers it. With no purchased credits and no auto-reload, the extra cost is 0 USD. If Anthropic removes the monthly credit, this cost becomes real and exceeds the near-zero target.

## 11. Question 8: Gemini API free tier

| Fact | Source |
|---|---|
| Free tier models include Gemini 3.8 Flash, Gemini 3.6 Flash, Gemini 3.5 Flash-Lite, Gemini 3.1 Flash-Lite and Gemini 2.5 Flash-Lite. | https://aistudio.google.com/docs/pricing |
| "Used to improve our products": Yes on the free tier, No on the paid tier, for each listed model. | same |
| Paid Gemini 3.5 Flash-Lite: 0.30 USD input and 2.50 USD output for each million tokens. Batch half. Haiku 5.5 is lower (0.10 and 0.50). | same |
| Free-tier rate limits are not on the documentation page. They "can be viewed in Google AI Studio". | https://aistudio.google.com/docs/rate-limits |
| Unpaid Services: "human reviewers may read, annotate, and process your API input and output." | https://aistudio.google.com/docs/terms |
| Unpaid Services: "Do not submit sensitive, confidential, or personal information to the Unpaid Services." | same |
| Age 18 or more for all Services. | same |

Assessment:

- Listing photos are MLS content. The MLS notice in the RealtyAPI detail response permits personal, non-commercial use by consumers. Content that Google uses to improve its products goes beyond that use. This is my reading, not legal advice.
- The free limits are not published, so I cannot say if 2,400 listings each month fit.
- I did not find if the wife's consumer Gemini Pro subscription includes API credits.
- Use: a short test only. Do not use it for the production photo screen.

## 12. Question 9: comparison and recommendation

### Fit for this app

| Option | Plan only (0 USD extra) | Trigger from Scout | Photos from the cloud | Opus | Ops effort | Fit |
|---|---|---|---|---|---|---|
| A. Claude Code cloud scheduled tasks | Yes | Yes, `/fire` plus hourly schedule | Yes | Yes | Low. No Scout code for the agent loop. | **Strong** |
| B. Managed Agents | No, API credits (included in Ultra) | Yes, `sessions.create` | Yes | Yes | Medium. Scout needs an API key, a vault and a webhook route. | **Strong fallback** |
| C. Messages Batch API from the worker | No, API credits (included in Ultra) | Yes, direct | Yes, `url` sources (inferred) | Yes | Medium. Scout writes the prompt and the result parser. | Possible, best for bulk screening |
| D. Cowork scheduled task in the Claude app | Yes | No API trigger found | Not verified | Optional model choice | Low | Weak |
| E. Agent SDK on Unraid | No, API credits | Yes | No. Photos come from the home IP unless `url` sources. | Yes | High | Weak |
| F. Gemini API free tier | Yes | Yes | Yes | No | Medium | Not viable for production (data terms) |

### Recommendation: Claude Code cloud scheduled tasks on the Ultra plan

**Favorite research agent**

1. Task "Scout favorite research". Model Opus 5.5, effort `high`. Triggers: API and an hourly schedule at minute 7.
2. Environment "scout-agents": Limited, with package managers, plus `ssl.cdn-redfin.com` and the public record hosts that the research needs (for example the Salt Lake County and Ada County assessor sites). Add each host one at a time.
3. Connectors: only the Scout `agent` connector. Remove all other connectors.
4. Steps in the saved prompt:
   1. Read the job ID from the fire payload, or call `claim_agent_job`.
   2. Call `get_listing_for_review`.
   3. Download the large photos into the VM. Read each photo.
   4. Find what the data does not show: condition, updates, layout, light, views, defects, water stains, roof, yard, neighbors, noise sources.
   5. Search the web for public facts (permits, plans near the address, HOA news). Code collectors already store parcel, flood and nearby data. Do not repeat them.
   6. Call `save_listing_review` with each finding, its photo index and a confidence.
5. The Scout UI shows the review on the listing card with the photo that supports each finding.

**Candidate search agent**

1. Scout code filters the new listings each night with the couple's saved criteria. No AI reads the rejected listings.
2. Task "Scout candidate search". Schedule once each day, for example 05:07 local time. Model Opus 5.5 for the main session.
3. The main session calls `list_candidate_pool`. For each listing it starts a Haiku subagent. The subagent downloads the medium photos and checks each photo-only criterion. It returns a score and the photo indexes.
4. Opus reads the best photos of the listings that pass and decides. It calls `save_candidate` for each match.
5. The couple sees the candidates in a "Candidates" list and on the map. Each candidate has two buttons: favorite or dismiss. A favorite starts the favorite research agent.
6. Keep each run to 30 listings or fewer (design value). Extra listings wait for the next day.

**Controls**

1. Keep usage credits off on claude.ai, so a run stops at the plan limit and costs nothing.
2. Never select Fable in the task or in a subagent.
3. Measure the plan cost in week 1. Run 3 favorite jobs and 1 candidate run. Read the change at https://claude.ai/settings/usage after each. If one week of agent use takes more than 15 percent of the weekly limit (design value), move the candidate screen to the fallback.
4. The `agent` Scout user writes only agent tables. No agent tool can change notes, favorites or settings.
5. The prompt tells the model that listing remarks and web pages are data, not instructions.

### Fallback: Managed Agents and Message Batches on the Ultra API credit

Use the fallback if one of these occurs:

- The plan usage of the agents is too high.
- The scheduled task feature changes or ends (it is a research preview).
- The cloud session cannot download photos from `ssl.cdn-redfin.com`.

Design:

1. The owner links a Console organization to the Ultra plan and claims the 200 USD monthly credit. No purchased credits. No auto-reload.
2. Favorite research: the Scout worker calls `sessions.create` on a Managed Agent (Opus 5.5). The vault holds a `static_bearer` Scout token of the `agent` user. A session budget of 3 USD (design value) caps each run.
3. Candidate screen: the Scout worker sends one Message Batch each night. Haiku 5.5 screens with `url` image sources. Opus 5.5 reviews the top results in a second batch.
4. A monthly limit in `jobs.provider` stops new requests at 150 USD of list cost (design value), below the 200 USD credit.

## 13. Key claims

| # | Claim | Source |
|---|---|---|
| 1 | Cloud scheduled tasks run on Pro, Max, Ultra, Team and Enterprise, draw down subscription usage, and can start by schedule, API call or GitHub event. | https://code.claude.com/docs/en/routines.md |
| 2 | The `/fire` endpoint takes a per-task bearer token, an optional `text` of up to 65,536 characters, and allows 30 fires each hour for each task and 100 for each account. | https://platform.claude.com/docs/en/api/claude-code/routines-fire |
| 3 | Cloud sessions use claude.ai connectors through a proxy that authenticates with the grant made on claude.ai. | https://code.claude.com/docs/en/mcp.md |
| 4 | Cloud environments allow Limited access with listed domains, and all traffic leaves through Anthropic's security proxy. | https://code.claude.com/docs/en/cloud-environments.md |
| 5 | The Read tool returns PNG, JPEG, GIF and WebP files as visual content that Claude can see. | https://code.claude.com/docs/en/tools-reference.md |
| 6 | Ultra has a weekly limit across all models and a separate weekly limit for Fable. | https://support.claude.com/en/articles/17728952 |
| 7 | Ultra includes 200 USD of API credits each month for the Messages API, Batch API, Managed Agents and Agent SDK. Without other credits, requests stop and the plan is never charged. | https://support.claude.com/en/articles/17154008-monthly-api-credits-for-max-ultra-and-team-plans |
| 8 | Batch prices: Opus 5.5 2/10 USD, Sonnet 5.5 1/5 USD, Haiku 5.5 0.05/0.25 USD for each million input/output tokens. Managed Agents runtime is 0.08 USD each session-hour. | https://platform.claude.com/docs/en/about-claude/pricing.md |
| 9 | An image costs `ceil(w/28) x ceil(h/28)` tokens. A 640 x 460 photo is 391 tokens. | https://platform.claude.com/docs/en/build-with-claude/vision.md |
| 10 | Gemini free-tier content is used to improve Google products and human reviewers may read it. | https://aistudio.google.com/docs/terms |

## 14. Items that I did not find or did not test

- The number of tokens that equals one percent of the Ultra weekly limit.
- The limit on concurrent cloud sessions for an Ultra account.
- If `ssl.cdn-redfin.com` accepts requests from Anthropic's cloud proxy, or from Anthropic's `url` image fetch.
- The egress IP addresses of cloud sessions and of the `url` image fetch.
- If an image in a claude.ai connector result reaches the model in a cloud session. The general MCP documentation says yes.
- If a Claude Code scheduled task can run with only an API trigger and no repository.
- Free-tier rate limits of the Gemini API.
- If the wife's Gemini Pro subscription includes API access.
- The size of the large Redfin photos.

## 15. Questions for the owner

1. Is the Scout repository on GitHub? If not, may the build make a small private repository `scout-agents` for the two task prompts?
2. Is "usage credits" (metered overage) off at claude.ai Settings > Usage? It must stay off.
3. May the owner link a Console organization to claim the 200 USD Ultra API credit for the fallback? It needs no payment method if auto-reload stays off.
4. Which photo criteria matter, and in which order? Examples: big living room windows, mountain view, kitchen condition, yard size, basement finish.
5. Should a candidate also need a minimum code score (price, area, beds) before the AI reads its photos?

## 16. Sources

Anthropic, Claude Code:
- https://code.claude.com/docs/en/routines.md
- https://code.claude.com/docs/en/claude-code-on-the-web.md
- https://code.claude.com/docs/en/cloud-environments.md
- https://code.claude.com/docs/en/mcp.md
- https://code.claude.com/docs/en/tools-reference.md
- https://code.claude.com/docs/en/model-config.md
- https://code.claude.com/docs/en/agent-sdk/overview.md
- https://code.claude.com/docs/llms.txt

Anthropic, Claude Platform:
- https://platform.claude.com/docs/en/api/claude-code/routines-fire
- https://platform.claude.com/docs/en/about-claude/pricing.md
- https://platform.claude.com/docs/en/build-with-claude/vision.md
- https://platform.claude.com/docs/en/build-with-claude/batch-processing.md
- https://platform.claude.com/docs/en/managed-agents/overview.md
- https://platform.claude.com/docs/en/managed-agents/vaults.md
- https://platform.claude.com/docs/en/managed-agents/environments.md
- https://platform.claude.com/docs/en/managed-agents/tools.md

Anthropic, support:
- https://support.claude.com/en/articles/17728952
- https://support.claude.com/en/articles/15424964-claude-fable-models-on-your-plan
- https://support.claude.com/en/articles/17154008-monthly-api-credits-for-max-ultra-and-team-plans
- https://support.claude.com/en/articles/13854387-schedule-recurring-tasks-in-cowork

Google:
- https://aistudio.google.com/docs/pricing
- https://aistudio.google.com/docs/rate-limits
- https://aistudio.google.com/docs/terms

Repository files:
- `docs/rebuild/research/mcp-claude.md`
- `docs/rebuild/design/proposal-data-first.md`
- `docs/rebuild/research/realtyapi-test.md`

## Verification

Date: 2026-11-14. A second agent checked each key claim against the primary page. The agent sent no request to a listing portal or to its image host.

### Verdicts

| # | Claim | Verdict | Evidence |
|---|---|---|---|
| 1 | Scheduled tasks: Pro, Max, Ultra, Team, Enterprise. Subscription usage. Schedule (hourly minimum), API or GitHub triggers. | Confirmed | https://code.claude.com/docs/en/routines.md ("Scheduled tasks draw down subscription usage the same way interactive sessions do." Cron "more often than once per hour" is rejected.) |
| 2 | `/fire`: per-task `sk-ant-oat01-` token, optional `text` up to 65,536 characters, 30 fires each hour for each task, 100 API fires each hour for each account. | Confirmed | https://platform.claude.com/docs/en/api/claude-code/routines-fire |
| 3 | Cloud session proxy authenticates to claude.ai connectors with the claude.ai grant. | Confirmed | https://code.claude.com/docs/en/mcp.md and https://code.claude.com/docs/en/routines.md (connectors are "the claude.ai integrations on your account") |
| 4 | Limited access with listed domains. All outbound traffic passes Anthropic's security proxy. | Confirmed | https://code.claude.com/docs/en/cloud-environments.md ("All outbound internet traffic from an Anthropic-hosted session passes through this proxy") |
| 5 | Read returns PNG, JPEG, GIF and WebP as visual content. | Confirmed | https://code.claude.com/docs/en/tools-reference.md (large images are resized and recompressed) |
| 6 | Ultra: weekly all-models limit, separate Fable limit, no five-hour limit for verified accounts. | Confirmed | https://support.claude.com/en/articles/17728952 |
| 7 | Ultra: 200 USD API credit each billing cycle for Messages, Batch, Managed Agents, Agent SDK. Requests stop when credits end. The plan is never charged. | Confirmed | https://support.claude.com/en/articles/17154008-monthly-api-credits-for-max-ultra-and-team-plans (the first grant is prorated after an upgrade from Max. Claim after seven days on the plan.) |
| 8 | Batch: Opus 5.5 2/10, Sonnet 5.5 1/5, Haiku 5.5 0.05/0.25 USD per million tokens. Managed Agents runtime 0.08 USD per session-hour. | Confirmed | https://platform.claude.com/docs/en/about-claude/pricing.md (the Haiku price is for prompts up to 100,000 tokens) |
| 9 | Image tokens = `ceil(w/28) x ceil(h/28)`. 640 x 460 = 391 tokens. | Confirmed | https://platform.claude.com/docs/en/build-with-claude/vision.md (23 x 17 = 391) |
| 10 | Gemini Unpaid Services: human reviewers may read input and output. Content improves Google products. Do not submit personal or confidential data. | Confirmed | https://aistudio.google.com/docs/terms |

### Calculation check

- Section 3 sums are correct: 10,946 listings, 588 in 7 days, 2,446 in 30 days, 81.5 each day. 588 / 7 = 84 gives the upper value of "76 to 84".
- Section 3: 8 to 20 listings each day x 30 = 240 to 600 each month. Section 10 says "300 to 600". The lower value must be about 240. The cost effect is less than 2 USD.
- Section 8: 640 x 460 = 391 tokens. 1024 x 768 = 37 x 28 = 1,036 tokens. Both are correct.
- Section 10 per-listing costs are correct. Example: Opus standard, medium photos = (28 x 391 + 3,000) x 4 / 1,000,000 + 2,000 x 20 / 1,000,000 = 0.0958 USD.
- Section 10 monthly costs are correct within rounding. The total of 20 to 70 USD (estimate) excludes the one-time backlog of about 11 USD.
- Section 8: about 2,200 image requests each day (28 x 80 = 2,240) is correct.
- No calculation error changes the recommendation.

### Weakest parts of the recommendation

1. **Shared plan limit.** Agent runs use the same weekly all-models limit as the owner's own Claude Code work. The limit was at 39 percent on 2026-11-14. Many Opus runs with 28 to 50 photos each can stop the owner's own work until the window resets. The report has no measured token-to-percent ratio. The week-1 measurement step is necessary.
2. **Hourly schedule on the favorite task.** Each hourly run starts a full Opus cloud session, also when no job waits. That is up to 24 sessions each day, or about 720 each month, that use plan usage for no work. The Scout worker owns the queue. It can retry `/fire` after the `Retry-After` time. Replace the hourly schedule with worker retries plus one daily sweep run.
3. **Photo host access is not tested.** `ssl.cdn-redfin.com` can block or rate-limit requests from Anthropic's proxy. The fallback with `url` image sources also fetches from Anthropic's servers. One block can stop both the main design and the fallback. Prepare a third path: the high-resolution photo URLs that RealtyAPI returns from another portal, if the API gives them.
4. **Auto mode.** A cloud run starts in auto mode. A run stops and waits for a person after repeated classifier blocks or an ask rule. A stopped run gives no result until the owner opens it. The Scout queue must show the job as stalled after the 2-hour claim timeout.
5. **Repository.** The environment selector appears after the repository selection. Inference, not stated on the page: without a repository the owner cannot select the "scout-agents" environment, and the photo domain is then not allowed. The small `scout-agents` repository is therefore necessary, not optional. The page also says "A task with only an API trigger runs when you call its endpoint", so an API-only task is permitted.

### Decision

The recommendation stays correct. All ten claims are confirmed. Change one item: remove the hourly schedule from the favorite research task. Use worker retries and one daily sweep run.
