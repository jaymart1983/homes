# Research: the Claude 100 USD plan (Max) for the Scout agents and the build

Date: 2026-11-14. Status: research. This file changes no code.

Input design: `design/subsystem-ai-agents.md` (revision 2). Owner decision: the owner changes from Ultra to the 100 USD plan in December 2026 (`OWNER-DECISIONS.md`).

Rules of this file:

- Each value with the word "estimate" is not a measured value.
- "Inference" means a conclusion from two or more published facts. No page states it directly.
- All sources were read on 2026-11-14.

## 1. Short answer

1. **The 100 USD plan is "Max".** It gives 5 times the Pro usage each five hours and each week. Ultra (200 USD) gives 10 times the Pro usage each week and has no five-hour limit for verified accounts.
2. **Inference: the Max weekly limit is about half of the Ultra weekly limit.** Max also adds a five-hour limit. Each agent run thus uses about two times the share that it uses on Ultra.
3. **Max includes Claude Code on the web, cloud scheduled tasks and API triggers.** The rules are the same as on Ultra.
4. **Max includes Fable**, up to half of the weekly limit, with a separate weekly Fable limit. The agents do not use Fable.
5. **Correction to the design:** the monthly API credit is **100 USD on Max**, not 200 USD. The 200 USD value is correct for Ultra only.
6. **The design open question has an answer:** the credit needs no payment method. When the credit ends, API requests stop. Anthropic never charges the plan.
7. **The plan share of the agents is still unknown.** Anthropic does not publish the limits in tokens. Test G4 must measure it on Max.
8. **Custom MCP connectors work on Max**, also in the phone apps.
9. **Recommendation:** on Max, make route B (Messages API and Batch API, paid from the 100 USD Max API credit) the primary route for both agents. Make route A (cloud scheduled tasks) the fallback. Reasons are in section 9.

## 2. Question 1: plan name and limits

### 2.1 Plans in November 2026

| Plan | Price each month | Five-hour limit | Weekly limit, all models | Fable | Monthly API credit |
|---|---|---|---|---|---|
| Pro | 20 USD (17 USD with annual billing) | Yes | Yes (base, 1x) | Not in the plan limits. Usage credits only. | None |
| **Max** | **100 USD** | **Yes, 5x Pro** | **5x Pro** | Up to half of the weekly limit. Separate weekly Fable limit. | **100 USD** |
| Ultra | 200 USD | None for verified accounts | 10x Pro | Up to half of the weekly limit. Separate weekly Fable limit. | 200 USD |

Sources:

- Prices and multiples: https://claude.com/pricing ("5x Pro usage" for Max; "Fable included, up to half your weekly limit").
- Max: https://support.claude.com/en/articles/11049741-what-is-the-max-plan ("five times the Pro plan's usage every five hours and every week").
- Ultra: https://support.claude.com/en/articles/17728952 (Ultra replaced Max 20x, 10 times the Pro usage each week, no five-hour limit for verified accounts).
- Fable: https://support.claude.com/en/articles/15424964-claude-fable-models-on-your-plan.

Notes:

- The old "Max 5x" and "Max 20x" names are gone. Max 20x became Ultra. The 100 USD plan is now only "Max".
- The pricing page also lists Team Premium seats at 100 USD (annual) or 125 USD (monthly) for each seat. That is a Team plan, not an individual plan. It does not fit a single owner.

### 2.2 Weekly limits for all models and for each model

- **All models:** Max has one weekly limit for all models. Its size is "5x Pro". Ultra has "10x Pro". Anthropic publishes no token value for either limit.
- **Inference:** Max weekly = about 50 percent of Ultra weekly. Both multiples use the same Pro base.
- **Fable:** up to 50 percent of the weekly limit, on Max and on Ultra. Fable use also counts in the all-models limit. "The 50% isn't extra capacity."
- **Opus, Sonnet, Haiku:** I did not find a separate weekly limit for these models. The usage article names only Fable. It also says that other limits "may apply to specific models or features". Source: https://support.claude.com/en/articles/11647753-how-do-usage-and-length-limits-work.
- **Five-hour limit:** Max has one (5x Pro). The period starts at the first message and resets in full five hours later. Verified Ultra accounts have none. Same source.
- **Reset:** the weekly limit resets at a fixed time each week for each account. Same source.
- **Shared limit:** claude.ai, Claude Code and Claude Desktop use the same limit. Source: same article and https://support.claude.com/en/articles/11145838-use-claude-code-with-your-pro-or-max-plan.
- **Usage credits (metered overage):** on Max they start after the five-hour limit. On Ultra they start after the weekly limit. Source: the Claude Code plan article above. The design keeps them off (owner action 1).

### 2.3 Downgrade timing

- I did not find a page that says when an Ultra-to-Max change takes effect.
- A cancellation takes effect at the end of the billing period (search result for https://support.claude.com/en/articles/8325617-cancel-your-pro-max-or-ultra-subscription). A downgrade can follow the same rule. This is not verified.

## 3. Question 2: Claude Code on the web, scheduled tasks and API triggers

| Feature | On Max | Plan rule | Source |
|---|---|---|---|
| Claude Code (terminal, IDE, desktop) | Yes | Shares the plan limits with claude.ai. | https://support.claude.com/en/articles/11145838-use-claude-code-with-your-pro-or-max-plan |
| Claude Code on the web (cloud sessions) | Yes | "Available on Pro, Max, Ultra, and Team plans." A session counts toward the plan limits. No separate charge for the cloud VM. | https://code.claude.com/docs/en/claude-code-on-the-web.md |
| Cloud scheduled tasks (was "routines") | Yes | "Available on Pro, Max, Ultra, Team, and Enterprise plans." Research preview. | https://code.claude.com/docs/en/routines.md |
| API trigger (`/fire`) | Yes | Part of scheduled tasks. "Available to claude.ai users only." Beta header `experimental-cc-routine-2026-04-01`. | same |
| Hourly run limits | Same on all plans | Scheduled runs 100 each hour for each account. Run now, API fires and one-off reruns: 30 each hour for each task. API fires: 100 each hour for each account. | same |
| Run at the plan limit | Same rule | Without usage credits, "additional runs are rejected until your usage window resets". | same |

The routines page has no rule that differs between Max and Ultra. The only difference for the agents is the size of the plan limits and the Max five-hour limit.

## 4. Question 3: Fable on Max

- Yes. Max includes Fable "up to half your weekly limit", at no extra cost. Source: https://claude.com/pricing and https://support.claude.com/en/articles/15424964-claude-fable-models-on-your-plan.
- Max has a separate weekly Fable limit. Its size is not published. Source: https://support.claude.com/en/articles/11049741-what-is-the-max-plan.
- At the Fable limit, the user can switch to another model or use usage credits.
- The agents never use Fable (design rule). No change is necessary in the agent design.
- **For the build:** on 2026-11-14 the owner's Fable limit on Ultra was at 76 percent. Inference: the Max Fable allowance is about half of the Ultra Fable allowance. Use Opus 5.5 as the default model for the build. Use Fable only for hard tasks.

## 5. Question 4: monthly API credit

### 5.1 Correction

| Plan | Monthly API credit | Design value | Status |
|---|---|---|---|
| Ultra | 200 USD | 200 USD | Confirmed |
| **Max** | **100 USD** | (not in the design) | **The design must use 100 USD after December 2026** |

Sources: https://platform.claude.com/docs/en/about-claude/api-credits-for-subscribers and https://support.claude.com/en/articles/17154008-monthly-api-credits-for-max-ultra-and-team-plans.

### 5.2 Rules (both sources)

1. The subscriber links one Claude Console organization at claude.ai Settings > Billing.
2. "You don't need to add a payment method to Claude Platform." This answers the open question in design section 2.3 and owner action 10.
3. A new subscriber can claim after 7 days on an eligible plan.
4. Each plan links to one Console organization. The owner cannot change the link without support.
5. Credits refresh each billing cycle. Unused credits expire at the end of the cycle. No rollover.
6. Covered: the Claude API (Messages and Batch), Claude Managed Agents, the Claude Agent SDK and the Console Playground.
7. Also covered: `claude -p` and the Agent SDK when they run with an API key of the linked organization. Not covered when they run with the plan sign-in.
8. Not covered: interactive Claude Code, scheduled tasks, extra usage in the Claude apps, and Claude on Bedrock, Vertex AI or Foundry.
9. With no other credits, "API requests stop until your next monthly API credits arrive. Usage is never charged to your Claude plan."
10. The credits do not change the plan limits.
11. Spend caps reset on the first day of each calendar month. Credits refresh on the billing cycle. These two dates can differ.
12. A Console workspace can have its own spend limit.
13. A linked organization moves to at least the Start rate-limit tier.

### 5.3 What happens at the downgrade

- The pages list "Upgrade from Max to Ultra" and "downgrade to an ineligible plan". They do not list a downgrade from Ultra to Max.
- Inference: Max is an eligible plan, so the credit continues at 100 USD. This is not verified. Check Settings > Billing after the change.

### 5.4 Prices for route B (verified on the platform pricing page)

Source: https://platform.claude.com/docs/en/about-claude/pricing.

| Model | Input | 5-minute cache write | Cache read | Output | Batch input / output |
|---|---|---|---|---|---|
| Opus 5.5 | 4 USD | 5 USD | 0.20 USD | 20 USD | 2 / 10 USD |
| Sonnet 5.5 | 2 USD | 2.50 USD | 0.10 USD | 10 USD | 1 / 5 USD |
| Haiku 5.5 (prompt up to 100,000 tokens) | 0.10 USD | 0.125 USD | 0.01 USD | 0.50 USD | 0.05 / 0.25 USD |
| Haiku 5.5 (prompt over 100,000 tokens) | 0.50 USD | 0.625 USD | 0.05 USD | 2.50 USD | 0.25 / 1.25 USD |

All prices are for each million tokens. Web search costs 10 USD for each 1,000 searches. The pricing page names the server tools `web_search_20260209` and `web_fetch_20260209`. This verifies the tool names that design section 2.3 marks "not verified on a platform page".

New fact for the design: a Haiku 5.5 request with a prompt over 100,000 tokens pays five times the price. The screen requests must stay under 100,000 tokens of prompt.

## 6. Question 5: do the two agents fit in Max?

### 6.1 What is known

- Anthropic publishes no token value for the weekly limit or the five-hour limit. I did not find a value on any primary page.
- The plan share of one run is therefore unknown. Test G4 measures it (design section 9.3).
- Inference: the share of one run on Max is about two times its share on Ultra.

### 6.2 Load in API list prices (estimate)

This table uses the token estimates of design section 9.2 and the prices of section 5.4. It shows the size of the load. It is not a plan share. The design states that its token estimates "may be several times too low or too high".

| Work each week | API list value each week (estimate) | Each month (estimate, x 4.35) |
|---|---|---|
| Candidate agent, 7 runs at the daily maximum (route A token profile) | about 6 to 8 USD | about 26 to 33 USD |
| Favorite agent, 5 reports (typical) | about 3 to 6 USD | about 13 to 27 USD |
| Favorite agent, 10 reports (weekly cap) | about 6 to 13 USD | about 27 to 55 USD |
| **Total, typical** | **about 9 to 14 USD** | **about 40 to 60 USD** |
| **Total, at the caps** | **about 12 to 20 USD** | **about 53 to 87 USD** |

Assumptions: new input priced as base input or cache write. Cache reads at the cache-read price. WebFetch extraction calls priced between the Haiku and Sonnet prices, because the model is not named.

### 6.3 Share of the weekly limit

| Item | Ultra | Max (inference) |
|---|---|---|
| Owner's all-models meter on 2026-11-14 | 39 percent | about 78 percent for the same work |
| Design rule "route A if S is 15 percent or less" | 15 percent of Ultra | 15 percent of Max = about 7.5 percent of Ultra |
| Agent share `S` | unknown (test G4) | about 2 x the Ultra value |

Conclusions (estimate):

1. I cannot give a measured share. No primary page gives the token value of one percent.
2. The 39 percent value was read during the week, not at the reset. During the rebuild, the owner's own work can use most of the Max weekly limit. Little room then stays for the agents.
3. The Max five-hour limit adds a second limit. A candidate run at the daily maximum (about 2.5 to 3.35 million cache-read tokens, design estimate) can use a large part of one five-hour window. The size of that part is unknown.
4. After the rebuild, the owner's own use can drop. The agents then have more room. Test G4 must run on Max, not on Ultra.

## 7. Question 6: custom MCP connector in the Claude phone app on Max

- Yes. "Add a connector by URL" works on the Free, Pro, Max, Ultra, Team and Enterprise plans. On Free, Pro, Max and Ultra each person adds it to their own account in Customize > Connectors. The Free plan permits one custom connector. Source: https://claude.com/docs/connectors/custom/remote-mcp.
- A connected connector is available on the web, desktop and mobile. Installing connectors on mobile is in beta. Add the connector on the web first. Source: `research/mcp-claude.md` section 4, from https://claude.com/docs/connectors/getting-started.md.
- The plan change has no effect on the Scout connector. The owner's wife can keep a Free account with one custom connector (`research/mcp-claude.md`).
- Connector chats use the plan limits. On Max, the couple's phone chats and the agents (route A) share the owner's smaller limit. The wife's chats use her own account.

## 8. Options compared for Max

Context: personal use, two users, one Unraid server, near-zero extra cost.

| Option | What | Extra cost each month | Uses Max plan limit | Fit |
|---|---|---|---|---|
| B. Messages API and Batch API from the Scout `worker`, paid from the Max 100 USD API credit | Design route B (AG-F) as primary for both agents | 0 USD while the credit covers it. Design estimate 27 to 66 USD list cost. | No | **Strong** |
| A. Claude Code cloud scheduled tasks on Max | Design route A, unchanged | 0 USD | Yes, about 2 x the Ultra share, plus the five-hour limit | Possible (fallback) |
| A+B split. Candidate screen on route B, favorite research on route A | Bulk work on the credit, research on the plan | 0 USD (candidate about 5 to 10 USD list on the credit) | Yes, favorites only | Possible, but two routes to build and run |
| E. Claude Agent SDK or `claude -p` on Unraid with an API key of the linked organization | Reuse the Claude Code agent loop, paid from the credit | 0 USD while the credit covers it | No | Weak. Claude Code WebFetch runs on the host, so web research leaves from the home IP address. |
| H. Manual review in the phone app (Claude or Gemini) | No automation | 0 USD | Yes (chat) | Keep as the always-available path |
| Ultra, unchanged | Keep the 200 USD plan | +100 USD each month | Yes | Not viable. Above the budget. The owner decided to change. |

## 9. Question 7: recommended changes to the AI agent design

### 9.1 Recommendation: route B primary on Max

Make route B the primary route for both agents from the first release. Keep route A as the designed fallback.

Reasons:

1. The Max credit (100 USD) covers the design estimate for route B (27 to 66 USD each month, design section 9.4). The extra cost stays 0 USD.
2. Route B uses no Max plan limit. The owner's own Claude work, the build and the couple's chats keep the full plan.
3. Route B has no five-hour limit problem.
4. The credit needs no payment method, and requests stop at the end of the credit. No surprise charge is possible. (Design open question, now answered.)
5. The Messages API and Batch API are not a research preview. Cloud scheduled tasks are.
6. The server tool names are now verified on the pricing page.
7. Route B removes outside parts: the `scout-agents` GitHub repository, two cloud tasks, two cloud environments, the "Scout Agent" connector, the GitHub 72-hour rule and the `/fire` client. This matches the owner rules "fewer external services" and "plain code in the app".
8. Route B is cheaper for bulk work. The candidate screen with Haiku in the Batch API costs about 5 to 10 USD each month (design estimate). The same work in Claude Code sessions is about 26 to 33 USD at list price (section 6.2, estimate), and the plan pays that in limit share.

Costs of this change:

- Scout must contain the agent loop code (AG-F): one Batch screen job and one Messages API tool loop for research. The design already specifies AG-F.
- The photo fetch origin of `url` image blocks is an inference. No page names it. Test it first (see 9.2 step 6).
- A Batch can take up to 24 hours. Candidates can be one day later than with route A.

### 9.2 Changes to the design text

1. Section 1 and section 2.1: change "Ultra plan" to "Max plan". Change the selected route to B. Change route A to "fallback".
2. Sections 2.3, 9.4 and 11 (action 10): change the credit from 200 USD to 100 USD. Remove "not verified" from the payment-method question.
3. Section 2.3: the Scout monthly stop stays at 60 USD list cost (design value). Add a Console workspace for Scout with a spend limit of about 80 USD (design value). This keeps about 20 USD for other API use.
4. Count the Scout stop by the billing cycle, not by the calendar month. The credit refreshes on the billing cycle.
5. Section 3: the `worker` queue stays. Replace the `/fire` call with a call to the local AG-F job. Remove the claim token lease for sessions, or keep it for the Batch result only.
6. AG-F acceptance: add a test that one image block with a `url` source on `img.scoutguide.net` works, and that the Worker log shows the request from Anthropic, not from the home IP address.
7. AG-F acceptance: each Haiku screen request has a prompt under 100,000 tokens. Above that size, Haiku costs five times more.
8. Section 4.1: the `/mcp/agent` mount, the `agent` user and the manifest are needed only for route A. Move them to the fallback work packages. The couple's tools on `/mcp` (section 4.5) stay.
9. Section 9.3: run test G4 on Max only if route A starts. Apply the rule with the Max meter.
10. Section 6.8: keep 10 favorites each week and 40 listings each day. At these caps the route B estimate is up to 66 USD, below the 100 USD credit.
11. Section 11 action 10: link the Console organization now, while the owner is on Ultra. The 7-day rule is then already met. After the change to Max, check that the credit shows 100 USD.
12. Section 13 risk 15: change "200 USD" to "100 USD". Without the credit, route B costs about 27 to 66 USD each month (estimate). With RealtyAPI at 49 USD the total is above the 50 USD budget. The owner must approve that cost first. Else use route A on the plan, then route H.

### 9.3 Fallback: route A on Max

Use route A (cloud scheduled tasks) when one of these conditions occurs:

1. Anthropic removes or reduces the Max API credit below the route B cost.
2. The `url` image test of step 6 fails, and a cloud session can download the photos (design test G2).
3. AG-F is not ready, and the owner wants the agents earlier.

For route A on Max, lower the use first: main cap 15, backlog 0, verify cap 6, orchestrator Sonnet 5.5 (the design "15 to 30 percent" settings). Fire the candidate run at a time when the owner does not work, so it does not take his five-hour window.

### 9.4 Advice for the build on Max

- The build uses interactive Claude Code. The API credit does not cover it.
- Inference: the Max weekly limit is about half of the Ultra weekly limit, and Max adds a five-hour limit. Many parallel subagents use the limit fast.
- Use Opus 5.5 as the default model. Use Fable only for hard design tasks.
- Keep usage credits off, or turn them on with a low monthly cap if a stop during the build is not acceptable. Usage credits cost money, so this needs owner approval.
- Gemini (the owner's Gemini Pro plan) can take chat and notebook work about Scout data. This leaves more Max limit for the build. The Gemini notebook and scheduled actions question is a separate research topic.

## 10. Open questions

1. When does a change from Ultra to Max take effect: at once or at the end of the billing period?
2. Does the linked Console organization stay linked after the change, and does the credit change to 100 USD at the next cycle?
3. How many tokens equal one percent of the Max weekly limit and of one Max five-hour window?
4. Does Anthropic fetch `url` image sources from its own servers (route B photo path)?
5. Which model runs the Claude Code WebFetch extraction call (only for route A)?

## 11. Sources

- https://claude.com/pricing
- https://support.claude.com/en/articles/11049741-what-is-the-max-plan
- https://support.claude.com/en/articles/17728952 (What is the Ultra plan?)
- https://support.claude.com/en/articles/15424964-claude-fable-models-on-your-plan
- https://support.claude.com/en/articles/11647753-how-do-usage-and-length-limits-work
- https://support.claude.com/en/articles/11145838-use-claude-code-with-your-pro-or-max-plan
- https://support.claude.com/en/articles/17154008-monthly-api-credits-for-max-ultra-and-team-plans
- https://support.claude.com/en/articles/8325617-cancel-your-pro-max-or-ultra-subscription (search result only)
- https://platform.claude.com/docs/en/about-claude/api-credits-for-subscribers
- https://platform.claude.com/docs/en/about-claude/pricing
- https://code.claude.com/docs/en/routines.md
- https://code.claude.com/docs/en/claude-code-on-the-web.md
- https://claude.com/docs/connectors/custom/remote-mcp
- https://claude.com/docs/connectors/getting-started.md (through `research/mcp-claude.md`)

## Verification

Date: 2026-11-14. A second agent checked each claim against the primary pages. The agent tried to prove each claim wrong.

### Verdicts

| # | Claim | Verdict | Evidence |
|---|---|---|---|
| 1 | The 100 USD plan is Max. 5x Pro usage each five hours and each week. Ultra is 200 USD. | Confirmed | https://claude.com/pricing ("5x Pro usage every 5 hours and every week"), https://support.claude.com/en/articles/11049741-what-is-the-max-plan |
| 2 | Ultra replaced Max 20x. 10x Pro each week. No five-hour limit for verified accounts. | Confirmed | https://support.claude.com/en/articles/17728952. Note: unverified Ultra accounts have a temporary limit. |
| 3 | Max has a five-hour limit, a weekly all-models limit and a separate weekly Fable limit. Fable can use up to half. No other per-model limit is published. | Confirmed | https://support.claude.com/en/articles/11049741-what-is-the-max-plan, https://support.claude.com/en/articles/15424964-claude-fable-models-on-your-plan, https://support.claude.com/en/articles/11647753-how-do-usage-and-length-limits-work. Note: the Fable cap is part of the weekly limit, not extra capacity. Anthropic can add "model and feature usage" limits at its discretion. |
| 4 | Max credit 100 USD, Ultra 200 USD. No payment method. No rollover. | Confirmed | https://platform.claude.com/docs/en/about-claude/api-credits-for-subscribers |
| 5 | With no other credit, API requests stop. Never charged to the plan. Credit does not cover interactive Claude Code. | Confirmed | https://support.claude.com/en/articles/17154008-monthly-api-credits-for-max-ultra-and-team-plans, https://platform.claude.com/docs/en/about-claude/api-credits-for-subscribers. Note: organizations invoiced through Anthropic sales are billed past the credit. Purchased credits or auto-reload also continue requests. |
| 6 | Scheduled tasks with API triggers on Pro, Max, Ultra, Team, Enterprise. They use subscription usage like interactive sessions. At the limit, runs are rejected without usage credits. | Confirmed | https://code.claude.com/docs/en/routines.md ("Usage and limits" section) |
| 7 | Opus 5.5 4/20, Sonnet 5.5 2/10, Haiku 5.5 0.10/0.50 USD. Batch 50 percent less. Haiku prompts over 100,000 tokens cost 5x. | Confirmed | https://platform.claude.com/docs/en/about-claude/pricing. Note: the Haiku prompt length counts all input tokens, also cache reads and cache writes. |
| 8 | Custom connectors by URL on Free, Pro, Max, Ultra, Team, Enterprise. On Max each person adds it to their own account. | Confirmed | https://claude.com/docs/connectors/custom/remote-mcp |
| 9 | Inference: Max weekly limit is about half of Ultra, so each run uses about 2x its Ultra share. | Confirmed (as an inference) | https://claude.com/pricing (5x Pro and 10x Pro, same Pro base). No page gives token values. The Max five-hour limit is an added limit that this ratio does not cover. |

### Other findings

1. Section 2.2, usage credits: on Max, usage credits start after the five-hour limit, the weekly limit or the Fable weekly limit. The report names only the five-hour limit. Source: https://support.claude.com/en/articles/11145838-use-claude-code-with-your-pro-or-max-plan.
2. Section 5.2 item 7: the support article confirms that `claude -p` and the Agent SDK with an API key of the linked organization use the credit. The platform page lists "Claude Code: No" with no qualifier. The two pages differ in detail. Route E is not selected, so this has no effect.
3. Section 5.2 item 8: no credit page names scheduled tasks. The statement "not covered" is an inference from the routines page (scheduled tasks use subscription usage). The inference is correct.
4. Section 5.3: confirmed. No credit page has a row for a change from Ultra to Max. The continuation of the credit at 100 USD stays not verified.

### Calculation check (section 6.2, factor 4.35)

| Row | Report | Correct value | Error |
|---|---|---|---|
| Candidate, 6 to 8 USD each week | 26 to 33 USD | 26 to 35 USD | Upper value low by about 2 USD |
| Favorites, 5 reports, 3 to 6 USD | 13 to 27 USD | 13 to 26 USD | Upper value high by about 1 USD |
| Favorites, 10 reports, 6 to 13 USD | 27 to 55 USD | 26 to 57 USD | Both ends off by 1 to 2 USD |
| Total typical, 9 to 14 USD | 40 to 60 USD | 39 to 61 USD | Rounding only |
| Total at the caps | 12 to 20 USD each week, 53 to 87 USD | 12 to 21 USD each week (row sum), 52 to 91 USD | Upper value low by about 4 USD |

- These errors are small. They do not change the recommendation. Route B uses the design section 9.4 values (27 to 66 USD). Those values are correct: 5 + 22 = 27 and 10 + 56 = 66.
- Section 6.3 values (78 percent, 7.5 percent of Ultra) are correct under the inference of claim 9.
- Section 9.2 step 3: 100 - 80 = 20 USD. Correct.

### Inconsistency

- Section 9.2 step 10 says that the cap estimate (66 USD) is below the 100 USD credit. Step 3 keeps the Scout stop at 60 USD. At the caps, the Scout stop can still stop requests late in the billing cycle. Design section 2.3 already states this. Either raise the Scout stop to about 70 USD (design value) or accept late stops at the caps.
- The workspace spend limit and the organization spend cap reset on the first day of each calendar month (credit page). The Scout stop counts by billing cycle (step 4). The workspace limit is thus only a backstop. It does not align with the credit cycle.

### Weakest part of the recommendation

1. Route B depends on the 100 USD credit after the change from Ultra to Max. No page confirms this case. If the credit stops or is lower, route B requests stop. The fallback then is route A on the smaller Max limit, which the build also uses.
2. The token estimates "may be several times too low or too high" (design). If the real load is two times the cap estimate (about 130 USD), the credit runs out in the cycle. API requests then stop until the next cycle. No charge occurs, but the agents stop.
3. Route B needs AG-F (agent loop code) before the agents run. Route A needs no agent loop code. On Max, the build of AG-F uses the smaller plan limit.
4. The `url` image fetch origin is not verified. If Anthropic does not fetch the photos, Scout must download them, possibly from the home IP address.

### Decision

The recommendation stays correct with the checked facts. All nine claims are confirmed. Add these items to the design changes:

- Confirm the credit amount in Settings > Billing after the change to Max before AG-F goes live.
- Keep each Haiku prompt under 100,000 tokens, counted with cache reads and cache writes.
- Align the Scout stop (60 USD) with the 66 USD cap estimate, or accept late stops.
