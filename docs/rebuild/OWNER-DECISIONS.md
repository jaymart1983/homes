# Owner decisions for the rebuild

This file records the owner's decisions. Each decision replaces a different statement in the research and design files. The plan must follow this file.

## Areas

- Utah: all of Salt Lake County, plus the city of Lehi. Davis County and Weber County are out. (2026-11-14)
- Idaho: the Boise area (Ada County), with southeast Boise as a separate area. Stop all other Idaho data.

## Listings

- Source: RealtyAPI, Redfin endpoints. Selected after the API test on 2026-11-14.
- Rule: use the API that gives current listings with pictures at the lowest cost.
- Price band: collect only listings from 225,000 USD to 1,200,000 USD. The owner uses the Zillow app for other listings. (2026-11-14)
- First load: the owner wants all listing data loaded at the start.
- Detail data and photo work (photo proxy, AI photo review) are scoped by filters: price, square feet, beds and baths.

## Places

- No ratings. Only the open or closed status of the business.
- Purpose: a map rule that shows clusters of 3 or more restaurants, coffee shops, wine bars or breweries within 1 block, with homes within 1 block.

## Local data

- A button on a listing requests a report: permits on the house (favorites), activity nearby (permits, road construction, plans) and full parcel data from the county GIS.

## AI

- Claude and Gemini connect through the public MCP server with authentication (see the MCP section).
- Claude and Gemini can read mail through MCP. (2026-11-14)
- Two cloud agents on Opus: a research agent for each favorite, and a candidate search agent with photo review.
- Build models (owner, 2026-11-14): Opus writes most of the code now, so the app works soon. Fable writes the detailed design specs for the hard packages and does the hard work only. After the Fable weekly reset (2026-11-19), Fable does a code review and clean-up of the Opus code. Research and planning agents use Opus. This replaces the rule "coding agents use Fable" and answers plan question Q1.

## Mail

- Open-source mail server on the Unraid server, with the mail in the Scout UI. Design: Stalwart.
- Phone mail apps (iPhone Mail, Gmail app) are not required. The Scout app is the only mail client. No Tailscale. (2026-11-14)
- Four Scout containers are accepted: db, app, worker, mail. (2026-11-14)
- Outbound relay: Cloudflare Email Sending (needs Workers Paid, about 5 USD each month). Reason: the owner wants as few external services as possible. (2026-11-14)

## Architecture

- Hybrid: database, app, worker and mail server on Unraid. Tunnel, inbound mail, outbound mail sending and the photo Worker on Cloudflare. (2026-11-14, from research/cloudflare-platform.md)
- Minimize external services. Prefer Cloudflare and Google services that the owner already has. (2026-11-14)
- Photos: on-view Worker proxy. R2 copy for favorites and AI candidates only. Never a bulk download.

## Gemini and Claude plans

- The owner has Gemini Pro. No Gemini notebook feed and no Gemini scheduled job. Each person uses the Gemini app with the Scout custom app. (2026-11-14)
- The owner will change his Claude plan to the 100 USD plan in December 2026. The AI agent design must work on that plan. (2026-11-14)

## Shared AI chat

- The owner wants shared chat threads: he, his wife and one AI agent in the same thread. More than one thread. A Notes section where they pin AI replies for later. (2026-11-14)
- Design: `design/subsystem-shared-chat.md`. Its MCP tool list is replaced by the MCP section below.
- General chat uses the Claude API with Sonnet, from the Scout backend, paid from the Claude plan API credit. (2026-11-14)
- Photo review and background research stay as Claude Code cloud agents (route A of `design/subsystem-ai-agents.md`). A delay of a few minutes is acceptable. This keeps "Two cloud agents on Opus". Route B (API) is not the primary agent route. (2026-11-14)
- The chat can start cloud jobs (house research, candidate scan). The result arrives in the thread. (2026-11-14)

## Gemini, Claude and the MCP server (simplified by the owner on 2026-11-14)

This section replaces all earlier statements about MCP write tools, the activity log and confirmation taps.

- Role of the MCP server: Gemini and Claude use Scout only to get stored data: favorites, listings, neighborhoods that the couple likes, place clusters, notes, reports and mail. The AI client does the thinking and the answer. Scout does not do the AI work for these chats.
- "@scout" marks a request that must use Scout. It does not limit web search or other tools in the thread.
- Each person adds the Scout MCP server as a custom app in his or her own Gemini account, and as a connector in Claude. The couple compares them. Agent agnostic: no feature may depend on one AI vendor.
- One write tool only: `send_to_scout`. It carries a conversation summary, plus additions and corrections to Scout data, with sources. A confirmation tap in Gemini is acceptable, because writes are infrequent.
- Server instructions tell the AI:
  1. Send a conversation summary to Scout from time to time, when the conversation has something worth keeping (preferences, likes, dislikes, decisions).
  2. Send a summary immediately when the conversation produces an addition or a correction to Scout data.
  3. Say which facts come from Scout and which come from the web.
- Scout AI (Sonnet through the API) reviews each submission as data. It stores the summary, writes notes to the Notes store (the Scouting plan) with person, AI client, time and links, and applies additions and corrections. Conflicts and changes to important fields (price, status) go to a review list. Audit log and undo for each change.
- Notes from one person's AI are visible to the other person's AI through the read tools. Example: the wife's Gemini sends a summary that says a school is very good. Later the owner's Gemini reads that note when he asks about the area.
- The Scouting journal in the Scout app is built from the conversation summaries and the notes. Scout does not log or analyze read calls for this purpose.
- No other write tools through MCP: no area report, no cloud job start, no delete, no mail send. These actions stay in the Scout app (UI and the shared chat).
- Tools accept a location (latitude and longitude, or an area name).
- MCP results include deep links to the Scout app or website. Results can include images, each with a link. Image display in Gemini is not confirmed.
- Tool labels: readOnlyHint true on each read tool. `send_to_scout` is labeled as a write tool (no false label).

## Accounts and purchases done by the owner (2026-11-14)

- Claude API: the Console organization is linked. The key file `claude-api_scout-guide-ai` works (test request on 2026-11-14 returned HTTP 200).
- RealtyAPI: first month of a plan at half price with a code from RealtyAPI. The paid plan is active from 2026-11-14. The first full load must happen before about 2026-12-14. The owner approved live listing pulls on 2026-11-14.
- Cloudflare Workers Paid: purchased.
- GitHub: a token file `github_pat_scout-guide` exists in the repository root. Git ignores it. The gh CLI is also signed in.

## Removed

- n8n, the route planner, ntfy, caddy, the browser scraper as the primary listing source.

## Kept

- "Drive with me" (Window Shop): nearby listings while the couple drives.
- Campgrounds and events as map layers. News as a feed.
