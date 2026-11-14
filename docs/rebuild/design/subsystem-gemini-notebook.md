# Subsystem design: shared Gemini notebook, Gemini scheduled actions, and the Claude 100 USD plan

Date: 2026-11-14. Status: design, revision 2 (after the facts review and the fit review). This document changes no code.

Inputs:

- `research/gemini-notebook.md` and `research/claude-plan-100.md`, with their Verification sections.
- `design/subsystem-ai-agents.md` (revision 2), `research/mcp-gemini.md`, `OWNER-DECISIONS.md`.
- `design/proposal-data-first.md` sections 1, 6 and 8 (containers, egress module, MCP server).
- `design/subsystem-mail.md` section 10 (MCP mail tools).
- Pages that the author read for revision 1 on 2026-11-14:
  - https://developers.google.com/workspace/drive/api/guides/manage-uploads (Drive upload with conversion).
- Pages that the author read for revision 2 on 2026-11-14:
  - https://support.google.com/gemininotebook/answer/18784282 (connected apps in Gemini Notebook).
  - https://support.google.com/gemininotebook/answer/16179559 (chat, chat actions, chat history).
  - https://support.google.com/gemininotebook/answer/16213268 (plans and limits).
  - https://support.google.com/gemininotebook/answer/17670842 (usage limits).
  - https://support.google.com/cloud/answer/7454865 (unverified apps).
- Pages that the design review (facts critic) read on 2026-11-14 and that this design uses: answer/16206563 (sharing), answer/17004255 (privacy), https://support.claude.com/en/articles/17154008 (monthly API credits).

Rules for this document:

- Where a verifier corrected a fact, this design uses the corrected fact.
- Each value with the word "estimate" is not a measured value.
- "Design value" means a value that this design selects. It has no source.
- "Verified" means that the research verifier confirmed the fact on a primary page on 2026-11-14.
- "Verified by the design review" means that a critic of this design read the primary page on 2026-11-14 and confirmed the quoted text.
- "Read for this design" means that the author of this design read the primary page on 2026-11-14. No second agent checked it.
- "Not verified" means that no primary page confirms the fact.

## 1. Direct answers to the owner

1. **"Gemini notebook" is a real product.** Google renamed NotebookLM to **Gemini Notebook** on 2026-07-16. Use the standalone Gemini Notebook app (web, iPhone, Android). Only that app can share a notebook.
2. **What the notebook can do with Scout data:** Scout writes 4 Google Docs (favorites with research, AI candidates, area comparison, criteria). The notebook syncs them every few minutes. You both ask questions about them and add your own material (HOA papers, school pages, videos).
3. **Weak point:** you probably do not chat in one common thread. Probably each person's chat is private. No Google page states the rule for shared notebooks. Check G-N1 decides. Shared sources and saved notes are the common ground.
4. **The notebook probably cannot call Scout live.** No Google page says that Gemini Notebook can use a custom app (MCP). Plan for no. Check G-N3 decides. Gemini Notebook connected apps work only on the web, not in the phone apps (N15). For live questions and edits, use the Gemini app or the Claude app with the Scout connector.
5. **Each person keeps the limits of his or her own Google plan.** Sharing does not give your wife your Pro limits (N16). Without an AI plan she has 50 sources for each notebook and lower compute limits (N17). Owner action 1 checks this.
6. **What Gemini schedules can do:** a read-only daily summary from Scout as a phone notice. Scout Web Push already sends "Research ready", so this design builds no Gemini summary. Gemini schedules cannot run the two research agents. They have no HTTP trigger, no documented photo view from Scout, and each Scout write needs a person to confirm.
7. **What changes on the Claude 100 USD plan (Max):** the weekly limit is about half of Ultra (inference), a five-hour limit applies, and the monthly API credit is 100 USD, not 200 USD.
8. **Agent proposal on Max (needs your approval, owner action 9):** both agents run in Scout's own `worker` code on the Messages API and the Batch API, paid from the 100 USD Max API credit (route B). Cloud scheduled tasks (route A) become the fallback.
   - Trade-off: route B saves plan limit and removes the GitHub repository and the cloud tasks. It adds the AG-F agent loop code, and the build of AG-F uses Max plan limit.
   - Condition: route B depends on the credit after the change to Max. No Anthropic page covers that change (C10). Test B-1 decides. Route B also depends on test B-2 for photos.
   - Your decision "Two cloud agents on Opus": the models still run at Anthropic. Only the loop code runs in the worker on Unraid. Opus 5.5 does the research and the final candidate check. Haiku 5.5 only screens.
9. **Added cost: 0 USD each month if test B-1 passes. Added containers: none.** Feed F1 adds one Google Cloud project with an OAuth client (free). Route B adds one Claude Console organization (free). Feed F2 needs no Google Cloud project (owner action 5 selects the feed).

## 2. Product facts

### 2.1 Gemini Notebook

| # | Fact | Status | Source |
|---|---|---|---|
| N1 | Google renamed NotebookLM to Gemini Notebook on 2026-07-16. It stays a standalone product, with full sync to the Gemini app. | Verified | https://blog.google/innovation-and-ai/products/gemini-notebook/notebooklm-gemini-notebook/ |
| N2 | The Gemini app does not show shared notebooks, also notebooks that you own. A notebook that contains Gemini app chats cannot be shared. | Verified | https://support.google.com/gemininotebook/answer/17003757?hl=en |
| N3 | A personal account can share a notebook with up to 50 users, as Viewer or Editor. An Editor can add and remove sources and notes. A Viewer can read sources and notes. The page does not say who sees whose chat. | Verified. The design review read the page again on 2026-11-14. | https://support.google.com/gemininotebook/answer/16206563?hl=en |
| N4 | "Chat history is retained and kept private to you." The page does not name shared notebooks. Another Google page says Gemini app chats in a notebook are "visible to collaborators". | Verified text, conflict open. Check G-N1 decides. | https://support.google.com/gemininotebook/answer/16179559?hl=en and answer/17003757 |
| N5 | Drive sources (Docs, Sheets, Slides) "are auto-updated and will sync every few minutes". | Verified | https://support.google.com/gemininotebook/answer/16215270?hl=en |
| N6 | A source holds up to 500,000 words or 200 MB. A Sheet holds up to 100,000 tokens. | Verified | same |
| N7 | Google AI Pro: 300 sources in each notebook, 500 notebooks, 500 notes in each notebook. "Subject to Change". | Verified | https://support.google.com/gemininotebook/answer/16213268?hl=en |
| N8 | Web URL sources do not refresh. | Not verified (third-party sources only) | https://www.nlmtools.com/blog/notebooklm-source-freshness-sync |
| N9 | Gemini Notebook can use a custom app (MCP). | Not found. Plan for "no". Check G-N3 decides. | https://support.google.com/gemininotebook/answer/18784282 (read for this design). The page describes connected apps (N15). It does not mention custom apps, MCP servers or shared notebooks. |
| N10 | A collaborator needs Drive access to a Doc so that the Doc works as a source for that collaborator. | Not verified. Check G-N2 decides. | none |
| N11 | The sharing page does not say whether a collaborator needs a paid plan to open a shared notebook. N16 covers the limits. | Verified (absence) | answer/16206563 |
| N12 | Personal account: notebook content "will not be used to directly train our foundational AI models, unless you choose to provide feedback". Feedback is reviewed by people and kept up to 3 years. Feedback includes Gemini chats in the notebook context "even if your Gemini Apps Activity is turned off". | Verified by the design review on 2026-11-14 | https://support.google.com/gemininotebook/answer/17004255?hl=en and answer/16179536 |
| N13 | Code execution in a notebook rolls out to Pro users "over the coming weeks" (from 2026-07-16). The chat page now lists "running code" as a chat action (N14). It does not name the plans. | Not verified for Pro now | blog post N1 and answer/16179559 |
| N14 | Chat actions in a notebook "include searching the web, running code, or creating downloadable files, charts, and images". "These new functions are experimental and in early development." | Read for this design. Verified by the design review. | https://support.google.com/gemininotebook/answer/16179559?hl=en |
| N15 | Connected apps in Gemini Notebook: "This feature is only available on the web." A new connected app "is enabled for all of your notebooks". A person can turn an app off for one notebook in Chat > "Configure Chat". "If an app is connected and enabled, Gemini Notebook automatically uses it" when a prompt mentions the app. The list is in Settings > Connected apps on notebook.google.com. The page names no app and does not mention collaborators. | Read for this design. Verified by the design review. | https://support.google.com/gemininotebook/answer/18784282 |
| N16 | "Sharing a notebook does not change the source limit for any collaborator." "Sharing a notebook does not change limits for any collaborator." Without an AI plan: 50 sources in each notebook. The page does not say which limit applies when a collaborator adds a source to another person's notebook. | Read for this design. Verified by the design review. The author found the second sentence in the Google Cloud section of the page. | https://support.google.com/gemininotebook/answer/16213268?hl=en |
| N17 | "Gemini Notebook has compute-based usage limits." Limits depend on prompt complexity, models, features and chat length. "The quota refreshes every 5 hours until you reach your weekly limit." AI Pro: "Four times higher than standard limits." The page gives no size for the weekly limit. It does not mention collaborators. | Read for this design. Verified by the design review. | https://support.google.com/gemininotebook/answer/17670842?hl=en |

### 2.2 Gemini scheduled actions and tasks

Google has two schedule products.

| # | Fact | Status | Source |
|---|---|---|---|
| S1 | Scheduled actions in chats: 10 active. Daily, weekly or monthly. Keep Activity must be on. Custom apps are not named. No plan is named. | Verified | https://support.google.com/gemini/answer/16316416?hl=en |
| S2 | Schedules for tasks: Google AI Pro or Ultra. 50 active. Once, hourly, daily, weekly, monthly, yearly. Gmail monitors and topic monitors. Keep Activity must be on. Run times are approximate. Runs can be skipped. | Verified | https://support.google.com/gemini/answer/17094710?hl=en |
| S3 | The subscriptions page lists "Tasks in Gemini" only under Ultra. The tasks help page says Pro or Ultra. | Verified conflict | https://gemini.google/subscriptions/ |
| S4 | Tasks can use custom apps. "Currently, Gemini requires manual confirmation for any write actions." | Verified | https://support.google.com/gemini/answer/17209137?hl=en |
| S5 | No HTTP trigger (webhook) exists for a task. | Verified (absence) | answer/17094710 |
| S6 | Gemini shows an image from a custom app result to the model. | Not found | https://developers.google.com/connected-apps/mcp/server-optimization says to put data in text |
| S7 | Custom apps work in chats and tasks. Conditions: age 18 or more, US, personal account, English, Keep Activity on. You add a custom app only in the Gemini web app. | Verified | answer/17209137 |
| S8 | Gems become read-only skills on 2026-11-17. Google removes Gems on 2026-12-17. | Verified | https://support.google.com/gemini/answer/18560919?hl=en |

### 2.3 Claude 100 USD plan (Max)

| # | Fact | Status | Source |
|---|---|---|---|
| C1 | The 100 USD plan is "Max". It gives 5 times the Pro usage "every five hours and every week". | Verified | https://claude.com/pricing and https://support.claude.com/en/articles/11049741-what-is-the-max-plan |
| C2 | Ultra (200 USD) gives 10 times the Pro usage each week. Verified Ultra accounts have no five-hour limit. | Verified | https://support.claude.com/en/articles/17728952 |
| C3 | The Max weekly limit is about half of the Ultra weekly limit. | Inference from C1 and C2 (same Pro base). No token value is published. | — |
| C4 | Max includes Fable up to half of the weekly limit, with a separate weekly Fable limit. Fable use counts in the weekly limit. | Verified | https://support.claude.com/en/articles/15424964-claude-fable-models-on-your-plan |
| C5 | Cloud scheduled tasks and the `/fire` API trigger are available on Pro, Max, Ultra, Team and Enterprise. They use plan usage. | Verified | https://code.claude.com/docs/en/routines.md |
| C6 | Max includes a 100 USD monthly API credit. Ultra includes 200 USD. No payment method is necessary. No rollover. | Verified | https://platform.claude.com/docs/en/about-claude/api-credits-for-subscribers |
| C7 | When the credit ends, API requests stop. Usage is never charged to the plan. This is true only with no purchased credits and no auto-reload. | Verified, with the condition | https://support.claude.com/en/articles/17154008-monthly-api-credits-for-max-ultra-and-team-plans |
| C8 | The credit covers the Messages API, the Batch API, Managed Agents, the Agent SDK and the Console Playground. It does not cover interactive Claude Code or scheduled tasks. | Verified (scheduled tasks: inference from C5) | same |
| C9 | Credits refresh each billing cycle. Spend caps reset on the first day of each calendar month. | Verified | same |
| C10 | The credit continues at 100 USD after a change from Ultra to Max. | Not verified. The credit page covers "Max to Ultra" upgrades and downgrades to ineligible plans. It does not cover Ultra to Max (design review, 2026-11-14). | same |
| C11 | On Max, usage credits (metered overage) start after the five-hour limit, the weekly limit or the Fable weekly limit. | Verified | https://support.claude.com/en/articles/11145838-use-claude-code-with-your-pro-or-max-plan |
| C12 | Custom connectors by URL work on Max, also in the phone apps. | Verified | https://claude.com/docs/connectors/custom/remote-mcp |
| C13 | Haiku 5.5 costs 5 times more when the prompt is over 100,000 tokens. Cache reads and cache writes count in the prompt length. | Verified | https://platform.claude.com/docs/en/about-claude/pricing |
| C14 | The date when a change from Ultra to Max takes effect. | Not verified | — |

## 3. Data feed from Scout to the notebook

### 3.1 Routes compared

| Route | What | Extra cost each month | Items the owner creates and keeps | Verdict | Reason |
|---|---|---|---|---|---|
| F1. Scout `worker` pushes Google Docs through the Drive API | The worker replaces the content of each Doc. The notebook syncs it. | 0 USD | One Google Cloud project, one OAuth client, one consent screen set to "In production", one client secret and one Drive refresh token in the Scout secret store | **Selected if the owner accepts these items (owner action 5)** | All logic is in the Scout repository. The Doc changes soon after a new report. Scope `drive.file` lets Scout change only the files that it created. |
| F2. Apps Script in the owner's Google account pulls a Scout export URL | A time trigger in Google calls Scout each night and writes the Docs. | 0 USD | One Apps Script with its time trigger, one Scout export token | **Fallback, or selected if the owner rejects the F1 items** | No Google credential on the Unraid server. No Google Cloud project to manage. But it adds one public, token-protected Scout route. The script runs outside Scout (its source stays in the repository). The Docs change only at the trigger time. |
| F3. Private web page as a URL source | The notebook reads a Scout URL. | 0 USD | One secret URL | Rejected | URL sources do not refresh (not verified). The secret is in the URL, and each collaborator sees it. |
| F4. Manual file | A person downloads a file from Scout and uploads it. | 0 USD | None | Rejected as a feed | Manual work each time. GN-3 builds the "Download for notebook" button as a last resort only. |
| F5. Gemini task with the Google Workspace app writes the Docs | A Gemini task reads Scout and writes Docs. | 0 USD | One Gemini task | Rejected | Each data change needs a confirmation (S4). A task cannot see a shared notebook (N2). |
| F6. Notebook connected app in the Gemini app adds sources | A Gemini chat adds sources to a notebook. | 0 USD | None | Rejected | The Gemini app does not show shared notebooks (N2). |
| F7. Scout custom app as a connected app inside Gemini Notebook | The notebook chat queries Scout live. | 0 USD | None beyond the Scout custom app | Not available now (N9). Check G-N3 decides. | Web only (N15). The iPhone app cannot use it. Write tools and automatic use need a risk review (section 3.6). |

### 3.2 Method (F1)

1. The owner creates a Google Cloud project in his personal account. He creates one OAuth client of the type "Web application".
2. He sets the consent screen to "External" and the status to "In production". Reason: a project in "Testing" gets refresh tokens that expire after 7 days (https://developers.google.com/identity/protocols/oauth2).
3. Scope: `https://www.googleapis.com/auth/drive.file` only. Google lists this scope as non-sensitive. Google's unverified-app page ties the warning screen and the 100-user cap to sensitive or restricted scopes. It does not name non-sensitive scopes (https://support.google.com/cloud/answer/7454865, read for this design). Google may thus show no warning. GN-1 records what the consent screen shows.
4. Redirect URI: `https://app.scoutguide.net/api/integrations/google/callback` (design value).
5. Scout Settings > Integrations > Google Drive shows a "Connect" button (admin only). The admin can select any Google account on the consent screen. Section 3.6 gives the account rule. The admin approves the consent screen one time.
6. The `app` stores the authorization code and the PKCE verifier in one encrypted job row. The `worker` exchanges the code for tokens. Reason: rule 1 of `proposal-data-first.md` section 1.2 says that only the `worker` calls outside hosts. The code lifetime is short (not verified), so the job runs at once.
7. The `worker` stores the refresh token in the Fernet secret store. It creates the Drive folder "Scout notebook feed" and one Google Doc for each enabled document of section 3.4. It stores each file ID in `ops.notebook_doc`.
8. To create a Doc, the worker uploads HTML with the Google Docs `mimeType`. Drive converts HTML and Markdown to Docs (verified on the manage-uploads page).
9. To replace a Doc, the worker sends `PATCH` (`files.update`) with an HTML upload. Google says: "When you upload and convert media during an update request to a Docs, Sheets, or Slides file, the full contents of the document are replaced." (verified). The page does not say that the file ID stays. Work package GN-2b tests it live.
10. HTML is the first format, because HTML has explicit tables. Markdown is the second format. GN-2b keeps the format whose tables survive the conversion.

### 3.3 Schedule

| Trigger | Documents | Rule |
|---|---|---|
| A research report is saved | D1 | Debounce: one export each 30 minutes or less (design value) |
| A candidate run finishes (Batch results stored) | D2 | Same debounce |
| A criteria change | D4 | Same debounce |
| Each night at 02:30 local time (design value) | D1 to D4 | Full export |
| "Export now" button in Settings | All | Admin only |

Rules:

- The job `notebook.export` computes a SHA-256 hash of each document. It uploads a document only when the hash changed. This keeps Drive and notebook sync work small.
- The worker never runs two exports at the same time (Procrastinate lock).
- Three failed exports in sequence write one `ops.notification` for the owner. The worker then tries only the nightly export until one export passes.

On F2, the Apps Script trigger time replaces the debounce and the nightly time. Scout serves the same documents.

### 3.4 Content

| Doc | Content | Size (estimate) |
|---|---|---|
| D1 "Scout favorites and research" | For each favorite: address, area, price, beds, baths, size, lot, HOA, status, list date, the notes that both users can see in Scout, and the newest research report as text with its source URLs. One Scout link for each listing. An excerpt of the listing description as a quoted block with the label "Listing text from the listing agent" (rule 9). | 1,500 to 2,500 words for each favorite. 40 favorites: 60,000 to 100,000 words. |
| D2 "Scout AI candidates" | Each candidate in state `new` or `favorite`: facts, score, each criterion verdict with confidence and reason, `verified` and `not_shown` flags. The "Weak matches" list as one short table. | About 150 words for each candidate. 200 candidates: about 30,000 words. |
| D3 "Scout area comparison" | Salt Lake County, Lehi, Boise and southeast Boise: active count, new this week, median price, price for each square foot, days on market, price cuts. Weekly rows for 12 months. From the `compare_areas` service. | Under 20,000 words |
| D4 "Scout search criteria" | Saved-search filters, photo criteria (label, definition, must or nice), criteria version and change dates. | Under 5,000 words |

News stays a feed in Scout, as the owner decided. This design exports no news digest. Scout adds one only if the owner asks.

Rules:

1. Each Doc starts with this line: "Generated by Scout on <date and time>. Do not edit. Scout replaces this text."
2. Do not export all listings. 13,132 rows at about 60 words each is about 790,000 words (verified calculation). This is above the 500,000-word source limit.
3. Keep each Doc under 150,000 words (design value). This saves compute for each chat question (N17, inference). If D1 grows above this, split it into D1a (Utah) and D1b (Boise).
4. No photos and no photo URLs. Signed photo URLs must not leave Scout. The notebook imports text only from a Doc.
5. No mail. No mail text, subject or address goes into a Doc.
6. No secrets, no tokens, no user e-mail addresses.
7. Scout links need a Scout login. A link alone gives no data.
8. The owner's notebook holds 300 sources on AI Pro (N7). The four Docs use 4 of them. A collaborator keeps the limits of his or her own plan (N16). Without an AI plan, that limit is 50 sources in each notebook.
9. The listing description excerpt has 150 words or fewer (design value). The builder removes control characters and URLs from it. Research report text from web pages gets the same URL rule, except the listed source URLs of the report.

### 3.5 Authentication

| Item | Value |
|---|---|
| Google credential (F1) | One refresh token with the `drive.file` scope, in the Scout secret store. The OAuth client secret is also in the secret store. |
| Scope effect | Scout can see and change only the files that Scout created. It cannot read other Drive files. |
| Token life | A refresh token can stop after 6 months without use (Google rule, not verified in this run). The nightly export uses it each day. |
| Revocation | The account that connected Scout can remove the access at myaccount.google.com > Security > Third-party connections. Scout then shows "Google Drive disconnected". |
| Egress | New seed row `google_drive` in the table `jobs.provider`. The GN-1 migration `scout/db/migrations/<n>_google_drive_provider.sql` inserts it. Class `licensed_api`. Hosts `oauth2.googleapis.com` and `www.googleapis.com`. Daily budget: 200 requests (design value). These hosts are not listing portals. |
| F2 export token | A read-only Scout token with the scope `export:notebook`, in the Apps Script properties of the owner's account. |

### 3.6 Privacy and account rule

Account rule:

- The Drive folder lives in the Google account that connects Scout. Default: the owner's account.
- The notebook lives in the account that holds Google AI Pro (owner action 1). The notebook is shared with the other person as Editor.
- The account that does not own the folder gets Viewer access to the folder. Viewers cannot change the Docs.

Privacy rules:

- Gemini Notebook content on a personal account is not used to directly train Google's foundation models, unless a person sends feedback (N12). Feedback includes Gemini chats in the notebook context, also with Gemini Apps Activity off. Do not use thumbs up or thumbs down on Scout content.
- Google's rules for Drive file content are not part of this research. Not verified.

Prompt injection:

- Text from listing agents and from web pages goes into the notebook. The notebook chat can search the web, run code and make files (N14). Connected apps are on for all notebooks of a person and work automatically (N15). Hostile text in a Doc can thus try to start a web search or a connected app action for the person who chats.
- The quoted-block label alone is not a control. This design uses these controls:
  1. Each person opens notebook.google.com > Settings > Connected apps in his or her own account. Connect no app that can send or change data (for example Gmail send, Drive write). Or turn such an app off for the Scout notebook in Chat > "Configure Chat".
  2. D1 holds only a short description excerpt with no URLs and no control characters (section 3.4 rule 9).
  3. GN-2a and GN-2b test a fixture description with an injected instruction.
  4. If check G-N3 shows the Scout custom app in Gemini Notebook, review its write tools before you enable it in the shared notebook. Gemini Notebook may use it automatically (N15). The page does not say that Gemini Notebook asks to confirm writes.

### 3.7 Gate checks and the rule that selects the feed

F1 is selected now, if the owner accepts its items (owner action 5). These checks need no code:

- G-N3a (about 2 minutes, estimate, owner action 2): run it now.
- G-N1 and G-N2 (about 20 minutes, estimate, owner actions 3 and 4): run them before the build of GN-1.
- G-N3b (about 5 minutes, estimate): run it after MCP-OAUTH is live and before the build of GN-1, only if G-N3a shows a way to add a custom app.

G-N1 passes when the wife opens the shared test notebook on her iPhone, asks a question, and sees a note that the owner saved. Chat visibility (private or common) is an observed fact, not a pass condition.

| Result | Action |
|---|---|
| G-N3a: Settings > Connected apps shows no way to add a custom app | Record it. Plan for "no" (N9). Skip G-N3b. Continue with the feed. |
| G-N3b: the Scout custom app works in the shared notebook on the web for both persons | Record it. Do the write-tool review of section 3.6. Default: build the feed anyway, because connected apps work only on the web (N15) and the wife uses the iPhone app. If both persons accept web only for Scout questions, do not build GN-1 to GN-3. |
| G-N3b: the Scout custom app works only for the notebook owner | Record it. Continue with the feed. |
| G-N1 and G-N2 pass | F1: build GN-2a, GN-3, GN-1 and GN-2b. F2: build GN-2a, GN-3 and GN-4. Share the folder as Viewer if G-N2 needed Drive access. |
| G-N1 shows a common chat (both persons see both chats) | Build as above. Tell your wife that the chats are visible to both of you. |
| G-N1: the wife sees a limit message within 10 questions, or cannot add a source | Record it. Give her AI Pro benefits (owner action 1, family group), or accept the lower limits. Keep D1 under 150,000 words. |
| G-N1 fails: your wife cannot open or chat in the shared notebook | Do not build the feed. Each person uses the Scout connector in his or her own Gemini or Claude app. The research reports and candidates stay in the Scout UI. |
| G-N2 fails: the Doc does not update in the notebook within 15 minutes, also with Drive access | Do not build GN-1 or GN-2b. Build GN-2a and GN-3 for the "Download for notebook" file (F4). Upload it one time each week. Check again after 3 months. |
| GN-2b: the notebook does not show the new text within 15 minutes after an API replacement | Change the update method to the Docs API `documents.batchUpdate` (the scope need is not verified in this design, and the egress row then needs `docs.googleapis.com`). Or change to F2. |
| GN-1 fails (OAuth setup or token problems), or the owner rejects the F1 items | Build GN-4 (Apps Script pull, F2). |

## 4. Agent assignment

### 4.1 Decision

This section is a proposal until the owner approves route B (owner action 9). It replaces recommendation 8 of `research/gemini-notebook.md` (both agents on cloud scheduled tasks). It follows the recommendation of `research/claude-plan-100.md`. On route B the models run at Anthropic. Only the loop code runs in the Scout worker. Opus 5.5 does the research and the final candidate check. Haiku 5.5 only screens, as in `subsystem-ai-agents.md`. The owner confirms in `OWNER-DECISIONS.md` that this meets "Two cloud agents on Opus".

| Job | Runs on | Route | Reason |
|---|---|---|---|
| Favorite research agent | Claude, Opus 5.5 | **Route B (proposed)**: Messages API tool loop in the Scout `worker`, with the server tools `web_search_20260209` and `web_fetch_20260209`. Paid from the Max API credit. | Needs photo review, web research and writes without a person. Gemini fails each of these (section 4.2). |
| Candidate search agent | Claude, Haiku 5.5 then Opus 5.5 | **Route B (proposed)**: Batch API from the Scout `worker`. Paid from the Max API credit. | Same. The Batch API is the cheapest path for the bulk screen. |
| Fallback for both agents | Claude | Route A: Claude Code cloud scheduled tasks on the Max plan, with the reduced caps | Starts by the rules of section 4.3. Also the selected route if the owner rejects route B. |
| Shared chat about Scout data and outside material | Gemini Notebook, shared | Feed F1 (or F2) | The only product with a notebook that two persons share. |
| Live questions and quick edits ("add a note", "mark this a favorite") | Each person's Claude app or Gemini app with the Scout MCP connector | — | Live data. Gemini asks to confirm each write. That is acceptable for a person. In Gemini, each account needs Keep Activity on (section 6.1). |
| Daily summary | Not built | — | Gemini schedules can make a read-only Scout summary, but Scout Web Push covers this need. |
| The couple's own monitors (news topics, Gmail filters) | Gemini tasks (S2). If tasks are not in the account (S3), scheduled actions in a chat (S1, 10 active, daily, weekly or monthly) for news topics. | — | Outside Scout. No Scout code. Gmail monitors need tasks. Custom apps in scheduled actions are not found. Test that case before you use Scout in one. |
| Notebook export | Scout `worker` code | — | No AI. Plain code. |
| The rebuild itself (coding) | Interactive Claude Code on the Max plan limit | — | The API credit does not cover interactive Claude Code (C8). Section 4.4 gives the build rule. |

### 4.2 Why no agent job moves to Gemini

| Need of the agents | Gemini task | Claude route B |
|---|---|---|
| Start from Scout | No HTTP trigger (S5) | The `worker` calls the API directly |
| See listing photos | Not documented for custom app results (S6) | `url` image blocks on `img.scoutguide.net`. The fetch origin is an inference, test B-2. |
| Write results without a person | No. Each write needs a confirmation (S4). Google says "Currently", so this can change. | Yes. The worker writes the results. |
| Model control | No model selection found | Fixed model IDs in code |
| Data use | Tasks need Keep Activity on. Chats can then train models and reach human reviewers (section 6). | API data (section 6.2) |
| Cost | 0 USD extra | 0 USD extra while the credit covers it |

If Google later removes the write confirmation, the trigger and photo gaps stay. The decision does not change.

### 4.3 Why route B on Max, and when route A starts

Reasons for route B:

1. The Max credit (100 USD) covers the design estimate of 27 to 66 USD each month (estimate, `subsystem-ai-agents.md` section 9.4). This depends on C10 and test B-1.
2. Route B uses no plan limit. The owner's build work, his own chats and the five-hour window stay free. On 2026-11-14 the owner used 39 percent of the Ultra weekly limit. The same work is about 78 percent of Max (inference).
3. No surprise charge is possible with no purchased credits and no auto-reload (C7).
4. The Messages API and the Batch API are not a research preview. Cloud scheduled tasks are.
5. Route B removes outside parts: the `scout-agents` GitHub repository, two cloud tasks, two cloud environments, the "Scout Agent" connector and the `/fire` client. This matches the owner's wish for fewer external services and plain code in the app.

Costs of route B: the AG-F agent loop code must exist before the agents run. Its build uses Max plan limit (verifier note in `claude-plan-100.md`). Route A needs no agent loop code.

Gate tests for route B (before go-live):

| Test | Method | Pass | Rule from the result |
|---|---|---|---|
| B-1 Credit | After the change to Max, open claude.ai Settings > Billing. | The linked Console organization shows a 100 USD monthly credit. | Fail: use route A with the reduced caps, then run test G4 on Max. |
| B-2 Photo fetch origin | Send one Messages request with one `url` image block that points at a signed `img.scoutguide.net` URL. Read the Worker log. | The model describes the image. The Worker log shows a source address that is not the home IP address. | Fail because the home IP address appears: stop. Route B must not send photo URLs. Use route A for photo work (cloud session downloads, path P-A). Fail because Anthropic cannot fetch the image: same rule. |
| B-3 Server tools | One research request with `web_search_20260209`, `web_fetch_20260209` and `blocked_domains` for the four portals. | Search gives results. A fetch of an allowed page works. A fetch of a blocked portal is refused. | Fail: the report keeps the photo and text sections and lists web research as a gap. |
| B-4 First month | Read the Scout cost counter at the end of the first billing cycle. | Cost is under the Scout stop (70 USD list cost, design value). | Above: lower the caps (favorites 5 each week, candidate main cap 15), or accept late stops in the cycle. |

Route A starts when one of these conditions occurs:

1. Test B-1 fails, or Anthropic removes or reduces the Max credit below the route B cost.
2. Test B-2 fails, and a cloud session can download the photos (test G2 of `subsystem-ai-agents.md`).
3. AG-F is not ready, and the owner wants the agents earlier.
4. The owner rejects route B (owner action 9).

Route A on Max uses the reduced caps: main cap 15, backlog 0, verify cap 6, Sonnet 5.5 orchestrator. Fire the candidate run at a time when the owner does not work. Then run test G4 on Max and apply the rule of `subsystem-ai-agents.md` section 9.3 with the Max meter.

Route H (manual review in the phone app) stays the path that is always available.

### 4.4 Build rule on Max

The owner said that the Max plan "should still provide enough usage for this". This rule tests that statement. It does not confirm it.

1. Read the all-models meter and the Fable meter at the end of day 3 of the first full Max week.
2. If one meter is above 45 percent (design value, 3 of 7 days is 43 percent), reduce the parallel subagents to 2.
3. If one meter is above 45 percent, use Opus 5.5 for routine coding packages. Keep Fable for hard tasks.
4. Read the meters again at the same point each week.
5. Keep usage credits off unless the owner decides otherwise (section 6.2).

Step 3 departs from the owner decision "Coding agents use Fable". The owner approves or rejects step 3 (owner action 14).

## 5. Changes to subsystem-ai-agents.md

Work package GN-5 applies these changes. GN-5 starts only after the owner approves route B (owner action 9). This design does not change that file. If the owner rejects route B, GN-5 applies only the Max plan changes: credit 100 USD, Max meter, reduced caps of route A.

| Section | Change (short form) |
|---|---|
| Header | Revision 3. Add inputs `research/claude-plan-100.md` and this design. |
| 1 Direct answer | Point 1: "Both agents run in Scout's `worker` on the Messages API and the Batch API, paid from the 100 USD monthly Max API credit." Point 5: the plan limit is no longer shared with the agents on route B. Point 6: route A (cloud scheduled tasks) is the fallback. Point 8: new outside parts on route B are one Console organization only. |
| 2.1 Decision | Platform column: route B for both agents. Trigger: a local `worker` job, not `/fire`. Add the owner approval date. |
| 2.2 Routes compared | Route A: "Fallback, on the Max plan". Route B: "Selected, Max API credit 100 USD". Route C: change "Ultra API credit" to "Max API credit". |
| 2.3 | Rename to "Selected route (route B) in short". Credit 100 USD. Remove "not verified" from the payment-method sentence (C6 answers it). Scout stop: 70 USD list cost, counted by billing cycle (design value). Add a Console workspace "Scout" with a spend limit of about 80 USD. Note that the workspace limit resets by calendar month, so it is only a backstop (C9). Each Haiku screen prompt stays under 100,000 tokens, counted with cache reads and cache writes (C13). |
| 2.4 | Rewrite as "Conditions that start route A" with the four conditions of section 4.3. |
| 3 Trigger and queue | Keep `jobs.agent_job` and `jobs.agent_run`. Remove `fired`, `session_url` and the claim token lease from route B. Keep them in a section "Route A only". The worker runs the agent loop as a Procrastinate task. |
| 4.1 and 4.4 | `/mcp/agent`, the `agent` user and the agent write tools are needed only for route A. Move them to the fallback work packages. Route B calls the same service functions in-process. |
| 4.3 Manifest | Route A only. Route B uses signed `url` image blocks valid for 25 hours or more (unchanged rule). |
| 4.5 | No change. The couple's tools stay on `/mcp`. |
| 6.8 | Keep 10 favorites each week and 40 listings each day. |
| 9.1 | Rewrite: route B uses the API credit, not the plan limit. Route A uses the Max weekly limit (about half of Ultra, inference) and the Max five-hour limit. |
| 9.3 | Run test G4 only if route A starts. Use the Max meter. |
| 9.4 | Credit 100 USD. Estimate 27 to 66 USD stays under it. |
| 10.3 | The egress row `api.anthropic.com` stays. Remove the `/fire` row for route B. |
| 10.4 | Add: route B data goes through the Claude API (section 6.2 of this design). |
| 11 Owner actions | Actions 3, 4, 5, 6, 7 and 9: route A only. Action 10: required now. Link the Console organization while still on Ultra, with no payment method, no purchased credits and no auto-reload. After the change to Max, run test B-1. |
| 12 Work packages | AG-F becomes a release-1 package (rename AG-B). Its acceptance adds tests B-1 to B-4. AG-4a, AG-4b (agent tools), AG-5 (manifest part), AG-6 (fire client), AG-7 and AG-8 move to a "Route A fallback" group. AG-0 keeps the report and findings schemas. |
| 13 Risks | Risk 1 and 2: apply to route A only. Risk 3, 4 and 16: route A only. Risk 15: credit 100 USD. Add a risk: the credit after the Ultra-to-Max change is not verified (C10). Add a risk: the build uses the smaller Max limit and the smaller Fable share, and the build of AG-F uses that limit too. |
| New cross reference | Research reports and candidates also flow to notebook Docs D1 and D2 (this design, section 3.4). |

## 6. Data-use and privacy settings

### 6.1 Google

| Setting or rule | Effect | Recommendation |
|---|---|---|
| Keep Activity (Gemini Apps Activity) | Custom apps, scheduled actions and tasks need it on (S1, S2, S7). With it on, Gemini app chats can train Google's generative models, and human reviewers read a subset. Reviewed chats are kept up to 3 years (https://support.google.com/gemini/answer/13594961). With it off, chats stay 72 hours. | Each account that uses the Scout custom app in Gemini, or a task, needs it on. The Scout results in that account then fall under the training and review rule. Each person decides for his or her own account (owner action 11). |
| Gemini Notebook feedback | Feedback with its prompts, sources and outputs goes to trained reviewers and is kept up to 3 years (N12). Feedback includes Gemini chats in the notebook context, also with Gemini Apps Activity off. | Do not send thumbs up or thumbs down on Scout content. |
| Gemini Notebook chat in the shared notebook | Not used to directly train foundation models (N12). | Use the Gemini Notebook app, not a Gemini app chat, for the shared Scout discussion. |
| Gemini Notebook chat actions | The chat can search the web, run code and make files (N14). Experimental. | Treat Doc text as data. Section 3.6 gives the controls. |
| Gemini Notebook connected apps | On for all notebooks of a person after connection. Used automatically. Web only (N15). | Each person connects no app that can send or change data, or turns it off for the Scout notebook (owner action 12). |
| Notebook with Gemini app chats | Cannot be shared (N2). | Do not add Gemini app chats to the "Scout" notebook. |
| Scout custom app tools | Read tools have `readOnlyHint: true`. Write tools ask for confirmation in Gemini. | No change to `proposal-data-first.md` section 8. |
| Mail through the Gemini custom app | The owner decided that Claude and Gemini can read mail through MCP (2026-11-14). With Keep Activity on, mail text that Gemini reads can train Google models and can reach human reviewers. | Default (owner decision): the consent page offers `mail:read` to the Gemini client (`subsystem-mail.md` section 10.3). Option for the owner: turn off `mail:read` for the Gemini client (owner action 10). |
| Drive OAuth app | Scope `drive.file` only. | Set the consent screen to "In production". |
| Plan limits in a shared notebook | Each collaborator keeps the limits of his or her own plan (N16). Limits are compute-based (N17). | Owner action 1 checks the wife's plan. G-N1 measures one day of use. |
| Family sharing | Pro family members get "select AI benefits". The list does not name custom apps or tasks. Each family member gets "their own full set of daily limits" (`gemini-notebook.md` section 2). | Do not depend on it until the second person checks the menu and G-N1. |

### 6.2 Claude

| Setting or rule | Effect | Recommendation |
|---|---|---|
| Model-training setting (each Claude account) | Covers chats with the Scout connector and route A sessions. With training off, retention is 30 days (`subsystem-ai-agents.md` section 10.4). | Keep it off in both accounts. |
| Usage credits (metered overage) | On Max they start after the five-hour, weekly or Fable weekly limit (C11). They cost money. | Keep them off. A low monthly cap needs an owner decision. |
| API credit organization | Requests stop at the end of the credit only with no purchased credits and no auto-reload (C7). | No payment method. No purchased credits. Auto-reload off. |
| Console workspace "Scout" | Its own API key and spend limit. | Spend limit about 80 USD (design value). The Scout key is only in the Scout secret store. |
| API data terms | Route B data goes through the Claude API of the linked organization. Anthropic's API data rules were not checked in this research. | Not verified. Check the Console privacy terms before go-live (owner action 7). |

## 7. Owner actions

1. Confirm which Google account holds Google AI Pro. Confirm whether your wife has AI Pro, or is in a Google One family group with AI benefits. The notebook lives in the Pro account (section 3.6).
2. **Check G-N3a (about 2 minutes, estimate).** In the Gemini Notebook web app, open Settings > Connected apps. Record the list. Record whether you can add a custom app. If you can, run G-N3b after the Scout MCP server is live: look for the Scout custom app, and test it in a shared notebook for both persons.
3. **Check G-N1 (about 5 minutes for the first part, estimate).** In the Gemini Notebook app, create a test notebook. Share it with your wife as Editor. Then:
   - You save one note.
   - Your wife opens the notebook on her iPhone, asks one question and finds your note. This is the pass condition.
   - Record whether each person sees the other person's chat.
   - Your wife adds one source and asks 10 questions in one day. Record each limit message.
4. **Check G-N2 (about 15 minutes, estimate).** Add one Google Doc as a source to the test notebook. Change the Doc. Check that the notebook answers with the new text within 15 minutes, for you and for your wife. Do this first with no Drive access for her, then with Viewer access to the Doc.
5. Select the feed route (section 3.1):
   - F1: you create and keep one Google Cloud project, one OAuth client, a consent screen "In production", a client secret and a refresh token. Create them (section 3.2 steps 1 to 4). Copy the client ID and the client secret into Scout Settings > Integrations > Google Drive. Do not paste them into a chat.
   - F2: you keep one Apps Script and one Scout export token. Scout then builds GN-4 in place of GN-1.
6. Link a Claude Console organization at claude.ai Settings > Billing now, while you are on Ultra. The 7-day rule is then met. Add no payment method. Leave auto-reload off.
7. Read the Console privacy terms for API data before route B goes live.
8. After the change to Max, run test B-1 (Settings > Billing shows 100 USD). Tell the build team the date of the change.
9. **Approve or reject route B** (worker plus Max API credit) as the primary agent route. Route A becomes the fallback. Record the answer in `OWNER-DECISIONS.md` under AI. State whether route B meets "Two cloud agents on Opus".
10. The Gemini client gets the `mail:read` scope by your decision of 2026-11-14. Option: turn it off for the Gemini client, because of the Keep Activity rule (section 6.1).
11. Each person decides whether Keep Activity is on in his or her own Google account. It must be on to use the Scout custom app in Gemini (section 6.1).
12. Each person checks Settings > Connected apps in Gemini Notebook. Connect no app that can send or change data, or turn it off for the Scout notebook (section 3.6).
13. Do not use thumbs up or thumbs down on Scout content in Gemini Notebook.
14. Approve or reject step 3 of the build rule on Max (section 4.4): Opus 5.5 for routine coding packages when a meter is high.

## 8. Work packages

Dependencies from other designs:

- **SECRETS, EGRESS, JOBS**: the secret store, the egress module and the job queue (`proposal-data-first.md` sections 2 and 6).
- **AG-1**: agent tables, including `core.research_report` and `core.candidate` (`subsystem-ai-agents.md`).
- **MCP-OAUTH**: the MCP server with OAuth (`proposal-data-first.md` section 8).
- **COMPARE**: the `compare_areas` service (`proposal-data-first.md` section 9.6).

File split between GN-1 and GN-3:

- GN-1 owns the "Connect" section of the Settings page and the OAuth routes (connect, callback) in `scout/scout/api/integrations_google.py`.
- GN-3 owns the status component and the status, export-now and download routes in `scout/scout/api/notebook_status.py`. GN-3 adds one import line to the Settings page.

| ID | Goal | Files | Depends on | Acceptance checks (pass or fail) |
|---|---|---|---|---|
| GN-0 | Gate checks for the notebook | `docs/rebuild/research/notebook-gate-tests.md` | Owner actions 2, 3 and 4 | The file records G-N3a, G-N1 and G-N2 results (G-N3b when it runs), the observed chat visibility, the limit messages, and the rule of section 3.7 that applies. |
| GN-1 | Google Drive connection (F1) | `scout/scout/export/notebook/google_oauth.py`, `scout/scout/api/integrations_google.py` (OAuth routes), `scout/web/src/routes/settings/integrations/+page.svelte` (Connect section), `scout/db/migrations/<n>_google_drive_provider.sql` (the `jobs.provider` seed row `google_drive`) | SECRETS, EGRESS, JOBS, GN-0 pass, GN-2a, owner action 5 = F1 | The "Connect" button is visible to the admin only. The `app` makes no outbound request in the flow (ledger test). The `worker` exchanges the code and stores the refresh token in the secret store. No token appears in a log line or an API response. The egress module refuses each Google host that is not `oauth2.googleapis.com` or `www.googleapis.com`. A revoked token gives the status "Google Drive disconnected" and one owner notice. `notebook-gate-tests.md` records what the consent screen shows. |
| GN-2a | Document builders and export job (fixtures and a mock Drive only) | `scout/scout/export/notebook/docs.py`, `scout/scout/export/notebook/templates/*.html`, `scout/scout/jobs/notebook_export.py`, `scout/scout/export/notebook/drive_client.py`, `scout/db/migrations/<n>_notebook_export.sql` (`ops.notebook_doc`: `doc_key`, `drive_file_id`, `enabled`, `content_hash`, `word_count`, `last_export_at`, `last_result`, `fail_count`) | AG-1, COMPARE, JOBS | With fixture data: D1 to D4 render. Each Doc starts with the header line. A fixture table with 6 columns and 20 rows renders as an HTML table and as a Markdown table. An unchanged hash sends no upload (mock Drive). A Doc over 150,000 words splits into D1a and D1b. The output contains no `img.scoutguide.net` URL, no portal URL, no mail text and no e-mail address (grep test). A fixture description with an injected instruction and a URL gives an excerpt of 150 words or fewer, with no URL and no control character, inside the labeled quote block. Three failed exports (mock Drive) give one owner notice. Two exports never run at the same time. The job sends 0 requests to a portal host (ledger test). |
| GN-2b | Live check of the feed (owner-assisted) | `docs/rebuild/research/notebook-gate-tests.md` (append) | GN-1 deployed, GN-2a, owner action 5 = F1 | A Doc in Drive keeps its file ID after `files.update`. The 6-column fixture table is a table in the Doc after conversion (HTML first, Markdown second, record the result). After an API replacement, the Gemini Notebook answer shows the new text within 15 minutes, for both persons. In a test notebook, a question about the injection fixture Doc starts no web search and no connected app action (record what the chat shows). |
| GN-3 | Export status and download in Settings | `scout/web/src/lib/components/settings/NotebookStatus.svelte`, `scout/scout/api/notebook_status.py` (status, export-now and download routes), one import line in `scout/web/src/routes/settings/integrations/+page.svelte` | GN-2a | The page shows, for each Doc: enabled switch, last export time, result, word count. "Export now" queues one job. A member user sees the status but cannot press "Export now". "Download for notebook" works for the admin and the member. The downloaded HTML equals the HTML that the builder gives to the Drive upload for the same data. |
| GN-4 | Feed F2 (build if the owner selects F2, GN-1 fails or the refresh token stops) | `scout/scout/api/notebook_export.py` (`GET /api/export/notebook/<doc>`), `scout/ops/google/apps-script/notebook_pull.gs` | GN-2a | The route needs a read-only export token with the scope `export:notebook`. A wrong token gives 401. The route returns the same HTML as GN-2a. The route answers in under 10 seconds with a 40-favorite fixture. The script writes the Doc in a test account. The repository holds no token value (gitleaks). |
| GN-5 | Update `subsystem-ai-agents.md` | `docs/rebuild/design/subsystem-ai-agents.md` | Owner action 9 answered | If route B is approved: each row of section 5 is applied, and AG-F is in release 1 with tests B-1 to B-4. If route B is rejected: only the Max plan changes of section 5 are applied. In both cases: no text says "Ultra plan" as the selected plan, and no text says "200 USD" except in a comparison with Ultra. |

Order:

1. GN-0 first (owner checks, no code).
2. GN-5 after owner action 9.
3. GN-2a and GN-3 after the agent tables exist.
4. GN-1 after GN-0 passes, GN-2a is done and the owner selects F1. Then GN-2b with the owner.
5. GN-4 only when the rules of section 3.7 call for it.

Estimated build size: GN-1, GN-2a and GN-3 about 2 to 3 days of work (estimate). GN-2b about half a day with the owner (estimate).

## 9. Risks and limits that the owner must know

1. **Probably no common chat thread.** Probably each person's notebook chat is private. No Google page states the rule for shared notebooks (N4). Check G-N1 decides. Shared sources and saved notes are the only shared output for sure. No Google or Claude product found in this research gives a live common thread.
2. **The notebook is probably not live.** No Google page says that Gemini Notebook can use a custom app. Plan for no. Check G-N3 decides. Even if it can, connected apps work only on the web (N15). Without it, the notebook sees Scout data only through the Docs. A new report appears after the export and the Google sync (minutes, not seconds).
3. **Not all listings are in the notebook.** Only favorites, candidates and area numbers. A question about other listings needs the Scout connector in the Gemini app or the Claude app.
4. **No photos in the notebook.** The Docs hold text and Scout links only.
5. **Gemini app chats with Scout can train Google models.** Custom apps and tasks need Keep Activity on in each account that uses them. Human reviewers can read a subset of chats. This covers all Scout data that a Gemini app chat reads, also mail, because the Gemini client gets `mail:read` by default.
6. **Gemini tasks need a person for each write.** A Gemini schedule cannot run the agents. Google says "Currently", so this rule can change.
7. **Tasks plan conflict.** One Google page says Pro or Ultra. The subscriptions page lists tasks only under Ultra. If tasks are not in your account, the Gemini task monitors (section 4.1) are not possible. Use scheduled actions in a chat (S1) for news topics. Gmail monitors then are not possible. Scout does not depend on either.
8. **Google can change the limits.** The notebook limits page says "Subject to Change". Gems end on 2026-12-17.
9. **Consent screen.** `drive.file` is non-sensitive. Google ties the unverified-app warning to sensitive or restricted scopes, so Google may show no warning. GN-1 records what the consent screen shows.
10. **The Max credit after the plan change is not verified (C10).** If it stops, route B stops with no charge. Route A then runs on the smaller Max limit, which your build work also uses.
11. **The Max limit is about half of Ultra (inference).** Max also has a five-hour limit. During the rebuild, your own Claude Code work can use most of it. The Fable share is also smaller, so coding agents on Fable reach the Fable limit sooner (inference). Section 4.4 gives the rule that checks this.
12. **Route B cost can be higher than the estimate.** The token estimates "may be several times too low or too high". If the load is above the credit, the agents stop until the next billing cycle. No charge occurs while auto-reload is off.
13. **The photo fetch origin of route B is not verified.** Test B-2 must pass before route B sends photo URLs. If it fails, the photo work goes to route A.
14. **Without the API credit, route B costs real money.** About 27 to 66 USD each month (estimate). With RealtyAPI at 49 USD, the total is above the 50 USD budget. The owner must approve that cost first. Else use route A, then route H.
15. **More outside parts, all from vendors you already use.** F1 adds one Google Cloud project with one OAuth client. Both feeds use one Drive folder and one notebook. Route B adds one Claude Console organization. No container is added.
16. **Owner edits in the Docs are lost.** Scout replaces the full content of each Doc. Put your own text in notebook notes or in your own sources.
17. **Prompt injection in the notebook can start a web search or a connected app action.** Listing text and web text go into D1. The notebook chat has tools (N14) and uses connected apps automatically (N15). Section 3.6 gives the controls.
18. **Your wife may have lower limits.** Each collaborator keeps the limits of his or her own plan (N16). Limits are compute-based and refresh every 5 hours up to a weekly limit (N17). Without AI Pro, she can reach a limit sooner. Owner action 1 and check G-N1 decide.
19. **Route B changes a recorded decision.** Your decision says "Two cloud agents on Opus". Route B keeps the models at Anthropic but runs the loop in the Scout worker. Owner action 9 decides.

## Appendix: cost

| Item | Cost each month |
|---|---|
| Gemini Notebook and sharing | 0 USD extra. Google AI Pro (19.99 USD) exists. |
| Gemini tasks | 0 USD extra if AI Pro includes tasks (conflict S3). Scheduled actions in chats need no plan (S1). |
| Drive storage for the Docs | 0 USD. A few MB (estimate). |
| Google Cloud project, Drive API (F1) | 0 USD. No paid Google Cloud service is used (estimate). |
| Apps Script (F2) | 0 USD (estimate). |
| Claude agents on route B | 0 USD extra while the 100 USD Max credit covers 27 to 66 USD (estimate), if test B-1 passes |
| Claude Max plan | 100 USD. The owner's own decision, not part of this design. |
| **Total added by this design** | **0 USD if test B-1 passes** |
