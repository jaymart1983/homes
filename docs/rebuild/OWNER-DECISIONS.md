# Owner decisions for the rebuild

This file records the owner's decisions. Each decision replaces a different statement in the research and design files. The plan must follow this file.

## Areas

- Utah: all of Salt Lake County, plus the city of Lehi. Davis County and Weber County are out. (2026-11-14)
- Idaho: the Boise area (Ada County), with southeast Boise as a separate area. Stop all other Idaho data.
- Collection areas (owner, 2026-11-20, replaces the Idaho line for listings): collect listings only in Salt Lake County and Lehi (the whole Lehi city polygon). Stop the Ada County (Boise) collection. Archive the Boise listings.

## Listings

- Source: RealtyAPI, Redfin endpoints. Selected after the API test on 2026-11-14.
- Rule: use the API that gives current listings with pictures at the lowest cost.
- Price band: collect only listings from 225,000 USD to 1,200,000 USD. The owner uses the Zillow app for other listings. (2026-11-14, replaced on 2026-11-20)
- No price band (owner, 2026-11-20, replaces the price band): collect all for-sale listings at each price, with detail data. This includes land, mobile homes and homes above 1,200,000 USD.
- First load: the owner wants all listing data loaded at the start.
- Detail data and photo work (photo proxy, AI photo review) are scoped by filters: price, square feet, beds and baths.
- Photo filter values (owner, 2026-11-14): price 600,000 to 1,000,000 USD, 3 to 6 beds, 2,500 to 4,000 square feet. This is the first value of `listings.detail_filter` for photo work.
- Zillow as a second source (owner, 2026-11-14). See `research/zillow-vs-redfin.md`.
  - Redfin stays the main source. Pull the Zillow For Sale search each day through RealtyAPI (`zillow.realtyapi.io/search/byaddress`, split by price so that each search has 1,000 rows or fewer). Cost: about 40 credits each day.
  - Link each Zillow row to the Redfin listing (address and ZIP, or a point less than 40 m away). Store the zpid as an external ID.
  - Add Zillow-only active rows as listings: FSBO, auction, bank owned, builder spec homes and agent listings. Do not show Zillow rows with marketing status `offMarket` as active.
  - Keep the price of each source. Show the newer price.
  - Zillow photos are on `photos.zillowstatic.com`, a portal image host. The same photo Worker rules apply.
  - First Zillow pull done on 2026-11-14: Salt Lake County and Lehi (38 credits), Ada County (21 credits). Raw files: `.realtyapi-samples/zillow-2026-11-14/`. Import them with 0 new requests.
- Open in Zillow or Redfin (owner, 2026-11-14, replaces "show a portal URL as plain text only" for this use): the listing panel has the buttons "Open in Redfin" and "Open in Zillow". Each button is a normal link that the person taps. Use `target="_blank"` and `rel="noopener noreferrer"`. No prefetch, no preview and no image from the portal. The app server never requests the portal page.
- First pull (owner, 2026-11-14): the lead pulled all search pages for Salt Lake County and Lehi (7 credits) and the detail data for each listing from 225,000 to 1,200,000 USD (about 5,517 credits). The owner then asked for Boise: the lead pulled the Ada County search pages (5 credits) and the detail data for its 3,924 listings in the band. The plan has 20,000 credits each month. The raw files are in `.realtyapi-samples/live-2026-11-14/` (git ignores the folder). The pipeline must import these files with a reprocess run that sends 0 requests. Do not delete `.realtyapi-samples/` (this replaces the L4a delta "the owner deletes the folder"). A copy is in `backups/realtyapi-pull-2026-11-14.tgz` (git ignores it). Do not request the same data again for the first load.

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
- Stay with Unraid (owner, 2026-11-14): the owner looked at Cloudflare Containers with PlanetScale Postgres and chose to keep the hybrid design. Reasons: PostGIS status on PlanetScale is uncertain, Stalwart cannot run in a Container, and the cost is higher. Containers plus a hosted Postgres stay the fallback only.
- R2 buckets created on 2026-11-14 by the lead: `scout-photos` and `scout-backups` (location hint wnam, private, no r2.dev access).
- Minimize external services. Prefer Cloudflare and Google services that the owner already has. (2026-11-14)
- Photos: on-view Worker proxy. R2 copy for favorites and AI candidates. Never a bulk download from the home IP.
- Photo filter set in R2 (owner, 2026-11-14, replaces "favorites and AI candidates only"): copy the high-resolution photos of each listing that passes the photo filter to the R2 bucket `scout-photos`. This covers all areas, Ada County included (owner confirmed on 2026-11-14). On 2026-11-14 this was about 1,953 listings and 60,326 photos (Salt Lake County and Lehi: 1,087 and 34,282. Ada County: 866 and 26,044). The copy runs through the photo Worker on the Cloudflare network, never from the home IP. Rate: 5 photo fetches each second at most, with random jitter, 4 at the same time at most. Halve the rate on each 429 or 403 response. Stop for 1 hour when the 403 breaker opens. Resume from the last photo. New listings that pass the filter are copied the same way.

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
- Apple Developer Program and Google Play developer accounts: created by the owner (2026-11-14).
- Firebase project `scout-guide-85dba` with the Android app `net.scoutguide.app` (2026-11-14). The files are outside the repository on the Mac: `~/.scout-guide/android/google-services.json` and `~/.scout-guide/android/fcm-service-account.json` (mode 600). The Android build copies `google-services.json` into `scout/mobile/android/app/` at build time (git ignores it). The FCM key goes to the worker file secrets on Unraid at deploy time. Never commit or print either file.
- Secret storage on the Mac (owner, 2026-11-14): the owner does not use 1Password for Scout. He uses Bitwarden for personal work. Runbooks tell him to save the human copy of each password, recovery code and key backup in Bitwarden. For a value that a build or script reads without a prompt, use the macOS Keychain (`security add-generic-password` and `security find-generic-password -w`) or a mode-600 file under `~/.scout-guide/`.
- Machine secrets (owner, 2026-11-16): each secret that a script or the lead agent needs goes in the Bitwarden folder `AiAutomation`. This includes API tokens, passwords, signing keys (as attachments) and backup passphrases. The lead agent may use each item in that folder. On Windows, `scout/ops/local/bw-load.sh` loads the folder into RAM (HANDOFF.md section 6.1). Do not add new secrets to files or to the macOS Keychain.
- Keys in the macOS Keychain (2026-11-14): `scout-guide-realtyapi`, `scout-guide-claude-api` and `scout-guide-github-pat` hold the values of the key files `realtyapi`, `claude-api_scout-guide-ai` and `github_pat_scout-guide`. Mac scripts read them with `security find-generic-password -s <name> -w`. Never print the value. Also in the Keychain: `scout-guide-cloudflare-token` (file `cloudflare_pat`), `scout-guide-rapidapi` (file `rapidapi`), `scout-guide-v1-secret-key` (file `scout_secret_key_fernet`, the old v1 SCOUT_SECRET_KEY) and `scout-guide-unraid-root` (file `unraid_root`).
- Cloudflare deploys (owner, 2026-11-14): the lead does the Cloudflare deploys with the token in the Keychain (`scout-guide-cloudflare-token`): photo Worker, R2 buckets, Email Routing, Email Sending, Tunnel and DNS. Build agents still do not deploy. The token (`cfut_`, checked 2026-11-14) reads the account, the zones `scoutguide.net` and `iamjason.net`, DNS, Email Routing, Workers and Tunnels. R2 was not enabled on the account on 2026-11-14: the owner must enable R2 in the dashboard once. The old token is kept as `scout-guide-cloudflare-old` (it returned 401). The key files in the repository root were deleted on 2026-11-14 after the Keychain copies were checked. The RapidAPI key is probably old and is not used.
- Unraid SSH (owner, 2026-11-15): the Windows build machine is the main builder. The lead session in WSL logs in to Unraid as root with the key `~/.ssh/unraid_key` (host alias `unraid` in `~/.ssh/config`). The lead uses SSH for deploys, logs, backups and checks on Unraid without asking first. These steps need a clear owner "yes" in chat first:
  - deleting data, volumes or appdata folders
  - restoring a database over live data
  - changing Unraid settings, users, shares, disks or the array
  Build agents in workflows still do not use SSH (CLAUDE.md section 4). The Mac key from 2026-11-14 still works until the owner removes it.
- CI and images (owner, 2026-11-16): GitHub stores the code and the versions only. The owner pays nothing to GitHub. No GitHub Actions jobs and no GHCR. CI runs on the Windows build machine in WSL (`scout/ops/ci/local-ci.sh`, timer `scout-ci.timer`). The result goes to GitHub as the commit status `local-ci`. The app image goes to the open-source registry `scout-registry` (CNCF Distribution) on Unraid, on `127.0.0.1:55500` only. Owner action 0.10 (GitHub read token) is not needed.
- Dependency age (owner, 2026-11-16): a new dependency version must be 7 days old or more, not 14. This replaces each "14 days" pin rule in PLAN.md, the designs and the code comments. Pins that were checked with the 14-day rule stay valid. No JFrog or other package proxy is required.
- Android upload key: `~/.scout-guide/android/upload.jks`, alias `upload`. Its password is in the macOS Keychain, service `scout-guide-android-upload`. The Android release build reads it with `security find-generic-password -s scout-guide-android-upload -w`.
- GitHub: a token file `github_pat_scout-guide` exists in the repository root. Git ignores it. The gh CLI is also signed in.

## Removed

- n8n, the route planner, ntfy, caddy, the browser scraper as the primary listing source.

## Kept

- "Drive with me" (Window Shop): nearby listings while the couple drives.
- Campgrounds and events as map layers. News as a feed.

## Decisions of 2026-11-16 (production move)

- Production runs on Unraid. The Mac is torn down. The tunnel token stayed the same.
- Secrets: the Bitwarden folder `AiAutomation` holds app and machine secrets. The lead saves each new secret that it needs without a question. The owner only unlocks the vault. Key files are attachments.
- Backups: the app database only (the code is in GitHub). The worker job writes to the 4 TB pool `/mnt/main/scout-backups`. Admin > Settings > Backups controls it. No Unraid User Script. The schedule is off until the owner turns it on.
- Mail: mailboxes `jason@` and `emily@`. Inbound mail waits in Cloudflare R2 (30 days) while the server is down. No Gmail copy.
- Listings: the global pause is off. RealtyAPI PRO plan. The lead reads plan facts (credits, extra credit price) from the provider, not from the owner.
- Amenity clusters for research areas: "Coffee + drinks" = 2 or more places in 1 block with a coffee shop and a bar, brewery or wine bar. "Food + coffee" = 3 or more places in 1 block with a restaurant and a coffee shop.

## Decisions of 2026-11-17 (AiR rebuild)

These decisions replace the sections "Mail" and "Shared AI chat" above, the mail line of the section "AI", the mail parts of "Architecture" and the mail line of "Decisions of 2026-11-16", and each rule that the chat never requests Opus. The plan is `docs/rebuild/AIR-PLAN.md` (decisions D1 to D7, accepted with their defaults).

- Planning, Compare and Mail are removed: the code, the tables and the web pages. The old shared chat, the plan notes, the journal and the preference profile go with them. The data goes with no export. The lead runs a database backup before the deploy. (D4)
- The Stalwart mail server is removed. Scout has three containers: db, app and worker. `scout/ops/runbooks/stalwart-teardown.md` gives the steps. Inbound mail (Email Routing to the Worker `scout-mail-edge`, the R2 bucket `scout-mail-inbound`) is removed. The Cloudflare Email Sending domain stays.
- Notification email: the worker sends each notification email through the Cloudflare Email Sending REST API with the file secret `cf_email_token`. (D5)
- AiR replaces the old chat: a Sonnet chat with tools in a dock beside the map, and Opus researcher runs in the worker queue. A hard cap of 100 USD each month covers all Scout AI features. AiR can request Opus for researcher runs. The main AiR thread belongs to each user. A File thread is shared by both users. (D6)
- AiR uses the Anthropic server tools web search and web fetch, with the portal deny list as blocked domains. (D3)
- The MCP endpoint `/mcp` is read-only. The tool `send_to_scout`, the submission parser and its review handlers are removed. The tables `core.submission` and `core.submission_item` stay. Claude and Gemini cannot read mail any more. (D1)
- The cloud-agent stack (`/mcp/agent`, the agent jobs, the candidates, `scout-agents/`) stays for now. Only its ties to the old chat are removed. A later change can remove it. (D2)
- CLAUDE.md changes are left to the owner. (D7)

## Decisions of 2026-11-19

- 2026-11-19 owner: sessions slide to 90 days of no use, so the installed app stays signed in.

## Decisions of 2026-11-20

- Areas: collect listings only in Salt Lake County and Lehi. Keep the whole Lehi city polygon. Stop the Ada County (Boise) collection: the Redfin search tiles, the Zillow sweep and the area flag `collect`. Archive the Boise listings (hidden, with the undo in `scout/ops/runbooks/listing-details.md`).
- Listings: no price band. Collect all for-sale listings at each price, with detail data: land, mobile homes and homes above 1,200,000 USD too. Each listing has `in_band` true.
- 2026-11-20 owner: Zillow pulls only the homes that Redfin lacks. Redfin stays the main source. The daily Zillow sweep uses the owner-and-other search (`listingType=By_Owner_and_Other`): FSBO, new construction (builder), foreclosures and auctions. No full Zillow sweep. Redfin and Zillow share the credits of one RealtyAPI account. This replaces "Pull the Zillow For Sale search each day" and its cost of about 40 credits each day (Listings, "Zillow as a second source").
- 2026-11-20 (owner: "All listings still get zillow link"): "Open in Zillow" for a listing with no zpid opens the Zillow address link `https://www.zillow.com/homes/<address slug>_rb/`. The zpid link wins when the listing has a zpid. The same link rules apply: a normal link that the person taps, no prefetch, no preview, no image, no server request.

## Decisions of 2026-12-05 (GitHub Actions CI, GHCR, single stack, PWA only)

- CI and images: move CI back to GitHub Actions (`.github/workflows/ci.yml`) and publish app images to GHCR (`ghcr.io/jaymart1983/scout-app`) in preparation for making the repository public. This replaces the 2026-11-16 local CI / `scout-registry` decision.
- Single stack: merge `preview` into `main`, deploy to `scoutv2` (`app.scoutguide.net`), tear down the `scoutpreview` stack (`app-test.scoutguide.net`), and remove the Cloudflare test/preview tunnels and DNS record.
- Remove v1: delete `archive/v1/`, `scout/db/migrate_legacy/`, legacy cutover test fixtures, and old Unraid v1/staging directories.
- PWA only: stop building native Android/iOS Capacitor apps (`scout/mobile/` removed). Phone usage is the installable SvelteKit PWA (Add to Home Screen + Web Push).
