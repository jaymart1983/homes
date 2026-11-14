# A shared Gemini notebook with Scout data, and Gemini scheduled actions

Research date: 2026-11-14.
Topic: a shared notebook for the couple with Scout data, and Gemini scheduled actions.
Scope: personal use, two users, one Unraid server at home, small monthly cost.

## Method and limits

- I read `research/mcp-gemini.md`, `design/subsystem-ai-agents.md` and `OWNER-DECISIONS.md` first. I did not repeat their research. I use their facts.
- I read Google help pages, Google blog posts, Google developer pages and Claude help pages. Each important fact has a URL.
- I did not test a Google product or a Claude product. No test account was available.
- I sent no request to a listing portal.
- Each value with the word "estimate" is not a measured value.
- Some Google pages disagree with each other. Section 11 lists each conflict.

## 1. Short answer

1. **"Gemini notebook" is a real product name now.** Google renamed NotebookLM to **Gemini Notebook** on 2026-07-16. Notebooks in the Gemini app are the same notebooks. They sync with the Gemini Notebook app.
2. **Sharing works only in the Gemini Notebook app.** The Gemini app does not show shared notebooks. A notebook that contains Gemini app chats cannot be shared.
3. **You do not chat in one thread together.** In a shared notebook, each person has a private chat history. The two of you share the sources and the notes. A good answer becomes shared when one of you saves it as a note.
4. **The notebook cannot call the Scout MCP server.** I found no Google page that says Gemini Notebook can use a custom app (MCP). Scout data must enter the notebook as sources.
5. **Best feed: Google Docs in Drive.** Google Docs, Sheets and Slides sources sync automatically "every few minutes". Web URL sources do not refresh. Scout keeps four or five Google Docs current. The notebook then always has current Scout data.
6. **Gemini has two schedule products.** "Scheduled actions" in chats (10 active). "Schedules for tasks" (50 active, Google AI Pro or Ultra). Tasks can use custom apps. Google requires a manual confirmation for each write action of a custom app.
7. **A Gemini schedule cannot replace the two Claude agents.** It cannot write findings to Scout without a person. No Google page says that it can see images from an MCP tool. Scout cannot start it with an HTTP call.
8. **Recommendation:** keep both agents on Claude Code cloud scheduled tasks. Use Gemini Notebook for the shared chat. Scout writes the agent reports into the notebook feed. Optional: one read-only Gemini morning digest through the Scout custom app.
9. **Added cost: 0 USD each month.** Google AI Pro (19.99 USD) and the Claude Max plan (100 USD from December 2026) exist already.
10. **Flag for the AI agent design:** it assumes the Ultra plan. On the Max plan, the weekly limit is about half of Ultra, and a five-hour limit applies. The monthly API credit is 100 USD, not 200 USD. Section 8 gives the changes.

## 2. Question 1: which Google products match "Gemini notebook"

### 2.1 The products in November 2026

| Product | What it is | Status |
|---|---|---|
| **Gemini Notebook** (was NotebookLM) | A standalone research app. It answers from the sources of one notebook. | Renamed 2026-07-16. Web, iPhone and Android apps. |
| **Notebooks in the Gemini app** | The same notebooks, shown in the side panel of the Gemini app. | Web launch 2026-04-08. Android and iPhone from 2026-04-30. |
| **Gemini Notebook connected app** | A connected app inside Gemini chats. It creates notebooks, adds sources and answers from a notebook. | Added 2026-10-23. On by default outside the EEA. |
| **Gems** | Saved custom instructions | Google turns Gems into read-only skills on 2026-11-17 and removes them on 2026-12-17 (`mcp-gemini.md` section 9). Not a notebook. |
| **Skills** | Reusable custom instructions | Not a notebook. Can be attached to a task or a schedule. |

Facts:

- "We're renaming NotebookLM to Gemini Notebook." The product "remains a standalone product". Source: https://blog.google/innovation-and-ai/products/gemini-notebook/notebooklm-gemini-notebook/
- The same post says that the Gemini app and Gemini Notebook have "full cross-app syncing".
- "Notebooks you create in Gemini Notebook will now automatically appear in Gemini's navigation." Renames, sources and custom instructions sync between the apps. Source: https://support.google.com/gemininotebook/answer/17003757?hl=en
- The iPhone app has the name "Gemini Notebook" from version 1.49.7. The current version is 1.66.8. It needs iOS 17 or later. Its home page has a "Shared" tab. Source: https://apps.apple.com/us/app/id6737527615

Conclusion: the product that fits the owner's words is **Gemini Notebook**. "Notebooks in the Gemini app" is the same data in a second window, but without sharing.

### 2.2 Comparison for the couple

| Item | Gemini Notebook app | Notebook in the Gemini app | Gem or skill |
|---|---|---|---|
| Share with a second person | Yes. Viewer or Editor by email. Personal accounts: up to 50 users. | No. "All shared notebooks created in Gemini Notebook, even ones you own, will not be visible in Gemini." "Notebooks that contain Gemini chats are private and cannot be shared." | Not examined. Gems end on 2026-12-17. |
| Chat by both persons | Yes, each person in the notebook. Each chat history is private ("in shared notebooks, your chat is visible only to you", Google statement in news reports). Notes are shared. | Only the owner | Not applicable |
| Source types | Google Docs, Slides, Sheets, PDF, docx, txt, md, CSV, pptx, ePub, images, audio, web URLs, YouTube URLs, pasted text, notes, Play Books, Gemini chats | Device files (PDF, documents, spreadsheets, images, audio, text, md), Drive files, URLs, copied text. Gemini chats are read-only context. | Not applicable |
| Limit for each source | 500,000 words or 200 MB. Sheets: 100k tokens. Slides: 100 slides. | Same notebooks | Not applicable |
| Sources in each notebook, Google AI Pro | 300 (Free 50, Plus 100, Ultra 500 or 600) | The help page says "up to 600 sources", by plan | Not applicable |
| Notebooks for each user, Google AI Pro | 500 | Same | Not applicable |
| Tools in a notebook chat | Answers from the notebook sources only | Notebook sources plus "web search and other tools". Custom apps are not named. | Skills work with connected apps |
| Mobile apps | Gemini Notebook for iPhone and Android | Gemini app for iPhone and Android | Gemini app |

Sources for the table:

- Sharing roles, 50 users, chat view: https://support.google.com/gemininotebook/answer/16206563?hl=en
- Gemini app limits on shared notebooks: https://support.google.com/gemininotebook/answer/17003757?hl=en and https://support.google.com/gemini/answer/16972047?hl=en
- Private chat history in a shared notebook: Google statement quoted by news reports in December 2025, for example https://9to5google.com/2025/12/16/notebooklm-chat-history/ . I did not find this sentence on a Google help page. Confidence: medium.
- Source types and size limits: https://support.google.com/gemininotebook/answer/16215270?hl=en
- Plan limits: https://support.google.com/gemininotebook/answer/16213268?hl=en . The page says "Usage Limits (Subject to Change)".
- Sharing "does not change the source limit for any collaborator": same page.

### 2.3 Plan rules for Google AI Pro

- Google AI Pro costs 19.99 USD each month or 199.99 USD each year. Source: https://one.google.com/about/google-ai-plans/
- Pro includes "Expanded access to features and models in Gemini Notebook". Same source.
- **Family sharing:** "Share storage and AI with up to 5 people." "Family plan members on a Google AI Pro plan can enjoy AI benefits and features at no extra cost." Same source.
- Each family member gets "their own full set of daily limits". Source: https://support.google.com/googleone/answer/14534406
- Effect: if only one of the two persons pays for Google AI Pro, a family group probably gives the other person the Pro benefits too. Google says "select AI benefits" on one page. Check that custom apps and tasks are in the family benefits before you depend on it. I did not find a list.
- Code execution in a notebook ("a secure cloud computer") was for Ultra on 2026-07-16. Google said it "will roll out to all Pro users on the web over the coming weeks". I did not confirm the current status for Pro.

## 3. Question 2: can the notebook use the Scout MCP server

### 3.1 Answer

- **Gemini Notebook app:** I found no Google page that says it can use a custom app or an MCP server. Its answers come from the notebook sources. Answer: not found, so plan for "no".
- **Notebook in the Gemini app:** a notebook chat can use "web search and other tools" and "any Gemini tools". The pages do not name custom apps. A test can show whether `@Scout` works in a notebook chat. But such a notebook is private. It cannot be shared.
- **Gemini Notebook connected app:** a Gemini chat or task can create a notebook, add sources and query it. No page says that it works with shared notebooks. The Gemini app does not show shared notebooks.
- Third-party guides say that consumer NotebookLM has no public API. Google has an API only for NotebookLM Enterprise (Google Cloud). Not examined further, because it is a paid Cloud product.

Sources:

- https://support.google.com/gemini/answer/16972047?hl=en
- https://support.google.com/gemininotebook/answer/17003757?hl=en
- https://workspaceupdates.googleblog.com/2026/10/take-actions-on-your-notebooks-from-Gemini-Notebook-directly-in-the-Gemini-app.html
- https://chromeunboxed.com/google-just-solved-geminis-biggest-research-bottleneck-with-direct-notebook-actions/ (third party)

### 3.2 Source types that can carry Scout data

| Source type | Refresh | Limit | Fit for Scout |
|---|---|---|---|
| Google Doc in Drive | Automatic. Drive files "are auto-updated and will sync every few minutes". A manual "Click to sync with Google Drive" button exists. | 500,000 words | **Strong.** Text, headings and tables. |
| Google Sheet in Drive | Automatic, same rule | 100k tokens. Multiple tabs become one source. | Possible for one compact table. The token limit is small. |
| Uploaded file (PDF, md, CSV) | No automatic refresh. Delete and upload again. | 500,000 words or 200 MB | Weak. Manual work each time. |
| Web URL | No refresh found. Third-party guides say the source is a snapshot. Delete and add again. | Text only. No images. "Paywalled webpages aren't supported." | Weak. A private URL needs a secret in the URL. |
| Image file | No refresh | No size limit stated | Weak. A bulk photo copy breaks the owner rule "never a bulk download". |
| Pasted text, notes | Manual | 500,000 words | Good for one-time material. |

Sources:

- https://support.google.com/gemininotebook/answer/16215270?hl=en
- Automatic Drive sync started 2026-05-26: https://www.edtechinnovationhub.com/news/notebooklm-adds-automatic-drive-syncing-to-keep-ai-research-sources-current (third party)
- Web sources do not refresh: https://www.nlmtools.com/blog/notebooklm-source-freshness-sync (third party). I did not find a Google page that says this. Confidence: medium.

## 4. Question 3: data feed from Scout to the notebook

### 4.1 Options

| Option | Refresh method | Limits | Authentication | Privacy |
|---|---|---|---|---|
| **F1. Scout pushes Google Docs with the Drive API** | The Scout `worker` replaces the content of each Doc after the daily data jobs and after each new research report. Gemini Notebook syncs within minutes. | Doc: 500,000 words. Drive API quotas are large for this volume (not examined). | A Google Cloud project with an OAuth client. Scope `drive.file` (non-sensitive). A refresh token in the Scout secret store. **The consent screen must be "In production"**, because a "Testing" project gets refresh tokens that expire in 7 days. An unverified app is limited to 100 new users. Two users is acceptable. | Data goes to the owner's Drive. Scout can change only the files that it created. |
| **F2. A Google Apps Script pulls from Scout** | A time trigger in the owner's Google account runs one time each day. It calls a Scout export URL and writes the Doc text. | Consumer quotas: 20,000 URL fetch calls each day, 6 minutes for each run, 90 minutes of trigger time each day. | A read-only Scout export token in the script properties. No Google credential on the Unraid server. | Same as F1. The script and its token live in the owner's Google account. |
| F3. Private web page as a URL source | No refresh. A person must delete the source and add it again. | Text only | The secret must be in the URL. Each collaborator who sees the source sees the URL. | The URL can leak. |
| F4. Manual file | A person downloads a Markdown file from Scout and uploads it. | 500,000 words | None | Good, but slow. |

Sources:

- Refresh token expiry for "Testing" projects: https://developers.google.com/identity/protocols/oauth2
- `drive.file` is non-sensitive: https://developers.google.com/workspace/drive/api/guides/api-specific-auth
- 100 new users for an unverified app: https://support.google.com/cloud/answer/7454865?hl=en
- Apps Script quotas: https://developers.google.com/apps-script/guides/services/quotas

### 4.2 Selection

- **Select F1.** It keeps all feed logic in the Scout code and the repository. It updates a Doc soon after a report is ready. The `worker` already sends outbound calls through an egress allowlist. Add `www.googleapis.com` and `oauth2.googleapis.com` (design value). This is not a listing portal. It does not risk the home IP reputation.
- **Fallback F2.** Use it if the Google OAuth setup fails or if the refresh token stops. It needs no Google credential in Scout. It needs one more public Scout route (`/api/export/notebook/<doc>`).
- F3 and F4 are not recommended.

### 4.3 F1 design in steps

1. The owner creates a Google Cloud project in his personal account. He creates an OAuth client of type "Web application". He sets the consent screen to "External" and "In production". Scope: `drive.file` only.
2. Scout Settings > Integrations > Google Drive shows a "Connect" button. The owner approves the consent screen one time. Scout stores the refresh token encrypted.
3. Scout creates a Drive folder "Scout notebook feed" and the Docs of section 5. Scout stores each file ID.
4. The owner shares the folder with his wife as Viewer. Reason: a Drive source can become "inaccessible" when a user loses access to the file. I did not find how Gemini Notebook handles a collaborator who has no access to a Drive source. Folder access removes this doubt.
5. The owner creates one notebook "Scout" in the Gemini Notebook app. He adds each Doc from Drive as a source. He shares the notebook with his wife as Editor.
6. The `worker` job `notebook.export` builds Markdown for each Doc. It replaces the Doc content. Two methods exist: a Drive upload with conversion, or the Docs API. Work package GN-1 tests which method keeps the tables. Not verified.
7. The job runs after the daily candidate run, after each new research report (debounced to one run each 30 minutes, design value), and one time each night.
8. Each Doc starts with a header line: "Generated by Scout on <date>. Do not edit. Scout replaces this text."
9. Scout Settings shows the last export time and the result. If an export fails 3 times, the owner gets a notice.

## 5. Question 4: which Scout data fits a notebook source

| Doc | Content | Size estimate |
|---|---|---|
| D1. Favorites and research | For each favorite: address, area, price, beds, baths, size, lot, HOA, status, list date, both persons' notes, and the newest research report as text. Each source URL of the report. A Scout link for each listing. Photo links only, no images. | About 1,500 to 2,500 words for each favorite (estimate). 40 favorites: about 60,000 to 100,000 words (estimate). |
| D2. AI candidates | Each candidate in state `new` or `favorite`: facts, score, each criterion verdict with confidence and reason, evidence photo links, `verified` and `not_shown` flags. The Weak matches list as one short table. | About 150 words for each candidate (estimate). 200 candidates: about 30,000 words (estimate). |
| D3. Area comparison | Salt Lake County, Lehi, Boise and southeast Boise. Active count, new this week, median price, price for each square foot, days on market, price cuts. Weekly rows for 12 months. | Under 20,000 words (estimate). |
| D4. Saved searches and photo criteria | Filters, photo criteria (label, definition, must or nice), criteria version and change dates. | Under 5,000 words (estimate). |
| D5. Local context digest (optional) | News feed items and nearby activity of the last 30 days, for the areas only. | Under 30,000 words (estimate). |

Rules:

- Do not export all listings. 13,132 listing rows at about 60 words each is about 790,000 words (estimate). This is more than the 500,000-word limit for one source. The active listings of the new areas are fewer, but their count is not known yet.
- Do not export photos. Gemini Notebook imports text only from a Doc and from a web page. Image sources would need a bulk photo copy.
- Do not export mail. See section 9.
- Keep each Doc under 400,000 words (design value). Split D1 into D1a and D1b by area if it grows above this.
- A notebook on Google AI Pro takes 300 sources. Five Docs use 5. The couple can add up to 295 of their own sources, for example school reports, HOA documents, moving checklists or city pages.

## 6. Question 5: Gemini scheduled actions

Google has two different schedule products. One Google page says this directly: schedules for tasks are separate from scheduled actions in Gemini chats.

| Item | Scheduled actions in Gemini chats | Schedules for tasks (Tasks in Gemini, the renamed Spark) |
|---|---|---|
| Plan | The page names no plan. "We're gradually making this feature available to all personal Google Accounts." | Google AI Pro or Ultra. Canceling or downgrading pauses the schedules. |
| Other conditions | Keep Activity on | Age 18 or more, personal account, Keep Activity on. Not in the EEA, Nigeria, Switzerland or the UK. |
| Apps | Web, mobile | Gemini mobile app, Mac app, web app |
| Count | 10 active | 50 active. 15 tasks at the same time. |
| Frequency | Daily, weekly, monthly | Once, hourly, daily, weekly, monthly, yearly. Gmail monitors (an email that matches a Gmail filter). Topic monitors. |
| Timing | "Responses for schedules are prepared in advance". Gemini prepares the content within the hour before the delivery time. | "Run times are approximate." Runs can be skipped at the usage limit, at 15 running tasks or at high traffic. |
| Tools | Connected apps. "That app must be connected." Custom apps, web search and Drive are not named. | Custom apps. Connected apps: Gemini Notebook, Google Workspace (Docs, Drive, Gmail, Sheets and more), Google Search, Maps. A remote browser. Code on a remote computer. Skills. |
| Confirmations | Not stated | Gemini asks for confirmation before it sends a message or changes or deletes data. Each task with web browsing asks for confirmation. Custom apps: "Gemini requires manual confirmation for any write actions". |
| Output | Web: an unread chat in the sidebar and on the Scheduled page. Mobile: a notification. | The task thread. A work panel shows the steps and the files. Text files open in Canvas. |

Sources:

- https://support.google.com/gemini/answer/16316416?hl=en (scheduled actions in chats)
- https://support.google.com/gemini/answer/17094710?hl=en (schedules for tasks)
- https://support.google.com/gemini/answer/17094507?hl=en (tasks)
- https://support.google.com/gemini/answer/17209137?hl=en (custom apps, write confirmation)

Conflict: the subscriptions page lists "Tasks in Gemini" only under Ultra, "in select countries". The tasks help page says Pro or Ultra. Source: https://gemini.google/subscriptions/ . This conflict is also in `mcp-gemini.md` claim 10.

## 7. Question 6: can a Gemini schedule use the Scout MCP server

| Need | Answer | Basis |
|---|---|---|
| Call Scout read tools | **Probably yes, in a scheduled task.** Custom apps work "in tasks or take quick actions in chat". For scheduled actions in chats, no page names custom apps. Not tested. | https://support.google.com/gemini/answer/17209137?hl=en |
| Read listing photos | **Not found.** Google's MCP standards say to put data in `TextContent`. No Google page says that Gemini shows an image from a custom app result to the model. The remote browser could open a photo URL, but "for every task that involves web browsing" Gemini asks for confirmation. | https://developers.google.com/connected-apps/mcp/server-optimization and https://support.google.com/gemini/answer/17094507?hl=en |
| Write findings to Scout | **Not without a person.** "Gemini requires manual confirmation for any write actions." A scheduled run thus waits for a person at each write. The Todoist help page gives the same rule for its MCP app in Spark. | https://support.google.com/gemini/answer/17209137?hl=en and https://www.todoist.com/help/todoist/todoist-and-ai/use-todoist-in-gemini-spark-dEb9IBNVY |
| Start from Scout | **No HTTP trigger found.** The only event triggers are Gmail monitors and topic monitors. Scout could send an email to a Gmail filter. That path is not tested and has no job ID contract. | https://support.google.com/gemini/answer/17094710?hl=en |

Conclusion: a Gemini schedule can give a **read-only summary** from Scout. It cannot run the photo review or write agent results without a person.

## 8. Question 7: Gemini schedules compared with Claude Code cloud scheduled tasks

### 8.1 Comparison for the two agents

| Item | Claude Code cloud scheduled task | Gemini task schedule |
|---|---|---|
| Trigger from Scout | Yes. `POST .../routines/<id>/fire` with a bearer token (`subsystem-ai-agents.md` section 3). | No HTTP trigger found. Time, Gmail filter or topic only. |
| Photo review | Yes. The session downloads photos through `img.scoutguide.net` and the Read tool shows them (`cloud-agents.md` claim 5). | Not found for MCP results. Browser path needs a confirmation. |
| Contact sheets and scripts | Yes. Bash and Python in the cloud VM. | Code on a remote computer exists. Not examined for photo work. |
| Write path to Scout | Yes. `/mcp/agent` tools with "Always allow". No person needed. | Each write action needs a manual confirmation. |
| Model control | Opus 5.5, Sonnet 5.5, Haiku 5.5 by subagent. A hook blocks other models. | No model selection found for tasks. |
| Model quality | One street-view study (`photo-screening.md`): Gemini 3.1 Pro 0.844, Claude Opus 4.6 0.803 agreement with experts. These are older models. No comparison for this task. | Same study |
| Plan cost | 0 USD extra. Uses the Claude plan. | 0 USD extra. Uses Google AI Pro. |
| Sharing with the wife | Tasks "belong to your individual claude.ai account. They are not shared with teammates." Results reach her through Scout and the notebook feed. | A task belongs to one Google account. Results are in that account's task thread. |
| Status | Research preview | Rolling out. Run times approximate. |

Sources:

- https://code.claude.com/docs/en/routines.md
- https://support.google.com/gemini/answer/17094710?hl=en
- `research/photo-screening.md` section on studies (source https://arxiv.org/html/2604.21102)

Result: **keep both agents on Claude.** The Gemini schedule fails three needs: the trigger from Scout, the photo review, and the write path without a person.

### 8.2 Effect of the change to the Claude 100 USD plan

The owner changes to the 100 USD plan in December 2026. The AI agent design names Ultra in many places. Facts:

| Item | Ultra (the design assumes this) | Max at 100 USD | Source |
|---|---|---|---|
| Cloud scheduled tasks | Yes | Yes. "Available on Pro, Max, Ultra, Team, and Enterprise plans." | https://code.claude.com/docs/en/routines.md |
| Weekly usage | 10 times Pro each week. Verified accounts have no five-hour limit. | 5 times Pro "every five hours and every week". A separate weekly Fable limit. | https://support.claude.com/en/articles/11049741-what-is-the-max-plan and https://support.claude.com/en/articles/17728952-what-is-the-ultra-plan |
| Monthly API credit (route B fallback) | 200 USD | 100 USD. The article lists one Max amount. | https://support.claude.com/en/articles/17154008-monthly-api-credits-for-max-ultra-and-team-plans |
| Credit end | Requests stop. The plan is never charged. | Same | Same |

Effects (inference from the table):

1. The weekly limit on Max is about half of Ultra. The agent share `S` of test G4 is thus about two times higher on Max than on Ultra. Run test G4 on the Max plan, after the change. The thresholds of section 9.3 stay.
2. The five-hour limit is new. A candidate run at the daily maximum and the owner's own work can meet in one five-hour window. Fire the candidate run in the early morning (it already follows the 04:30 refresh).
3. Route B: the cost estimate of 27 to 66 USD each month is still under the 100 USD credit. The Scout stop at 60 USD list cost stays under the credit.
4. The owner's statement "that should still provide enough usage" is not verified. Test G4 decides. If `S` is too high, the design already has the cuts and route B.
5. The design file `subsystem-ai-agents.md` must change "Ultra" to "Max" and "200 USD" to "100 USD" in sections 1, 2, 9 and 11.

## 9. Question 8: Google data-use rules on Google AI Pro

| Area | Training | Human review | Setting |
|---|---|---|---|
| Gemini app chats, Keep Activity on | "Google uses your activity to provide, develop, and improve its services (including training generative AI models)." | "A subset of chats are reviewed by human reviewers." Reviewed chats are kept up to 3 years, disconnected from the account. | Keep Activity off stops training on future chats, but chats stay 72 hours. Custom apps, schedules, tasks and notebook Drive sources **need Keep Activity on**. |
| Gemini app chats with a notebook | Follow the Keep Activity setting | "May be used ... with the help of human reviewers" | Same |
| Files added as notebook sources in Gemini | "Not used directly for training our generative AI models" | Not stated | None |
| Gemini Notebook app, personal account | Content "will not be used to directly train our foundational AI models, unless you choose to provide feedback." | Feedback (thumbs up or down) and its prompts, sources and outputs are "Reviewed by specially trained teams". Kept up to 3 years. | Do not send feedback on Scout content. |
| Workspace account (for comparison) | "Will not be used to train AI models." | Not reviewed, also with feedback | Not applicable to the couple |
| Custom apps | Google does not monitor or secure them. Data that leaves Gemini follows the app's privacy rules. | Not applicable | Not applicable |
| Paid plan | The Privacy Hub states no different rule for Google AI Pro. | Same | Same |

Sources:

- https://support.google.com/gemini/answer/13594961?hl=en (Gemini Apps Privacy Hub)
- https://support.google.com/gemininotebook/answer/17004255?hl=en (Gemini Notebook privacy and terms)
- https://support.google.com/gemininotebook/answer/16179536?hl=en (feedback)
- https://support.google.com/gemini/answer/17209137?hl=en (custom apps)

Effects for Scout:

1. Gemini Notebook chats have better rules than Gemini app chats for a personal account. Use the Gemini Notebook app for the shared chat.
2. The Scout custom app in the Gemini app needs Keep Activity on. Each Scout result in a Gemini app chat can thus be used for training and can be read by a human reviewer.
3. **Flag on an owner decision:** "Claude and Gemini can read mail through MCP." Mail text that a Gemini app chat reads falls under rule 2. Recommendation: do not give the mail tools to the Gemini custom app, or tell the couple about this rule first. The owner decides.
4. Listing photos and text: the MLS notice permits personal, non-commercial use (`subsystem-ai-agents.md` section 10.4). This is not legal advice.

## 10. Question 9: recommendation

### 10.1 Recommended design

```
Claude Code cloud tasks (owner's Max plan)
   favorite research agent ─┐
   candidate search agent ──┤ writes through /mcp/agent
                            v
                     Scout database (Unraid)
                            │ worker job notebook.export (Drive API, drive.file)
                            v
          Google Drive folder "Scout notebook feed" (owner's account)
          D1 favorites + reports, D2 candidates, D3 area comparison,
          D4 criteria, D5 local digest (optional)
                            │ automatic Drive sync, every few minutes
                            v
          Gemini Notebook "Scout" (owner), shared with wife as Editor
          + the couple's own sources (HOA documents, school pages, notes)
                            │
              both persons chat on iPhone, Android or web
```

Jobs for each product:

| Job | Product | Reason |
|---|---|---|
| Favorite research agent | Claude Code cloud task | Trigger, photos, writes without a person (section 8) |
| Candidate search agent | Claude Code cloud task | Same |
| Shared chat about Scout data and other material | Gemini Notebook, shared | The only product with a shared notebook for two persons |
| Live questions and quick edits ("add a note", "mark favorite") | Claude app or Gemini app with the Scout MCP server | Live data. Writes need a confirmation in Gemini, which is acceptable for a person. |
| Morning digest (optional) | One Gemini scheduled task in the wife's account: "Every day at 07:00, use @Scout to list new candidates and price cuts." Read tools only. | Read-only. Arrives as a phone notification. Test first. |

No agent job moves to Gemini.

### 10.2 Steps

1. **Check G-N1 (5 minutes, estimate):** the owner opens the Gemini Notebook app. He creates a test notebook and shares it with his wife as Editor. She opens it on her iPhone and asks a question. Both check that each chat history is private and that a saved note is visible to the other person.
2. **Check G-N2:** add one Google Doc as a source. Change the Doc. Check that the notebook shows the change within 15 minutes. Check that the wife can see the source when she has no Drive access, and again with Viewer access to the folder.
3. Work package **GN-1** (Scout code): Google OAuth connection, `notebook.export` job, Markdown builders for D1 to D4, the export status in Settings. Acceptance: the Doc has the header line, the tables survive, a failure 3 times gives a notice, and the job sends no request to a listing portal.
4. Work package **GN-2** (optional): the read-only morning digest. Acceptance: the task runs on 5 days in sequence and asks for no confirmation.
5. Update `subsystem-ai-agents.md` for the Max plan (section 8.2 of this report).

### 10.3 Fallback

- If the Drive API connection fails, use **F2**: an Apps Script in the owner's Google account pulls a Scout export URL each night and writes the Docs.
- If Gemini Notebook sharing fails, or the wife cannot use it, each person uses the Scout MCP server in his or her own Gemini or Claude app. The research reports and candidates stay visible in the Scout UI.

### 10.4 Cost

| Item | Cost each month |
|---|---|
| Gemini Notebook, sharing, tasks | 0 USD extra. Google AI Pro at 19.99 USD exists. |
| Drive storage for the Docs | 0 USD. A few MB (estimate). Pro includes storage. |
| Google Cloud project for the Drive API | 0 USD. No paid Google Cloud service is used (estimate, Drive API quota prices not examined). |
| Claude agents | 0 USD extra on the Max plan, if test G4 passes |
| **Total added** | **0 USD** |

## 11. Conflicts and items not found

1. Chat privacy in a shared notebook: one Google page says that Gemini chats are "visible to collaborators if you share your notebook". The same page says that notebooks with Gemini chats "cannot be shared". News reports quote Google: "your chat is visible only to you". Check G-N1 settles it for the Gemini Notebook app.
2. Tasks plan: the tasks help page says Pro or Ultra. The subscriptions page lists Tasks only under Ultra.
3. Custom apps in a notebook chat: not found on a Google page.
4. Custom apps in scheduled actions in chats: not found.
5. Image content from a custom app result: not found.
6. Web URL source refresh: only third-party sources say "no refresh".
7. Whether a family member gets custom apps and tasks: not found.
8. Whether a collaborator needs Drive access to a Drive source: not found.
9. The best Drive method to replace a Doc and keep its tables: not tested.
10. One Gemini help page variant says "You cannot add files from Google Drive as sources" for notebooks in the Gemini app. Another page says Drive sources need Keep Activity on. The Gemini Notebook app page says Docs, Sheets and Slides are supported sources. The design uses the Gemini Notebook app.

## 12. Key claims

| # | Claim | Source |
|---|---|---|
| 1 | Google renamed NotebookLM to Gemini Notebook on 2026-07-16. It stays a standalone product with full sync to the Gemini app. | https://blog.google/innovation-and-ai/products/gemini-notebook/notebooklm-gemini-notebook/ |
| 2 | Shared notebooks are not visible in the Gemini app. Notebooks that contain Gemini chats cannot be shared. | https://support.google.com/gemininotebook/answer/17003757?hl=en |
| 3 | A personal account can share a notebook with up to 50 users as Viewer or Editor. An Editor can add and remove sources and notes. | https://support.google.com/gemininotebook/answer/16206563?hl=en |
| 4 | Google Docs, Sheets and Slides sources sync automatically every few minutes. A source holds up to 500,000 words. Sheets are limited to 100k tokens. | https://support.google.com/gemininotebook/answer/16215270?hl=en |
| 5 | Google AI Pro gives 300 sources in each notebook and 500 notebooks. | https://support.google.com/gemininotebook/answer/16213268?hl=en |
| 6 | Schedules for tasks need Google AI Pro or Ultra, allow 50 active schedules, and have no HTTP trigger (time, Gmail filter or topic). | https://support.google.com/gemini/answer/17094710?hl=en |
| 7 | Gemini requires a manual confirmation for each write action of a custom app. | https://support.google.com/gemini/answer/17209137?hl=en |
| 8 | Gemini app chats with Keep Activity on can train models and reach human reviewers. Custom apps and schedules need Keep Activity on. | https://support.google.com/gemini/answer/13594961?hl=en |
| 9 | Claude cloud scheduled tasks work on the Max plan. They belong to one account and are not shared. | https://code.claude.com/docs/en/routines.md |
| 10 | The Max plan gets a 100 USD monthly API credit. Ultra gets 200 USD. | https://support.claude.com/en/articles/17154008-monthly-api-credits-for-max-ultra-and-team-plans |

## 13. Sources

Google, primary:

- https://blog.google/innovation-and-ai/products/gemini-notebook/notebooklm-gemini-notebook/
- https://blog.google/innovation-and-ai/products/gemini-app/notebooks-gemini-notebooklm/
- https://support.google.com/gemininotebook/answer/17003757?hl=en
- https://support.google.com/gemininotebook/answer/16206563?hl=en
- https://support.google.com/gemininotebook/answer/16215270?hl=en
- https://support.google.com/gemininotebook/answer/16213268?hl=en
- https://support.google.com/gemininotebook/answer/17004255?hl=en
- https://support.google.com/gemininotebook/answer/16179536?hl=en
- https://support.google.com/gemini/answer/16972047?hl=en
- https://support.google.com/gemini/answer/16316416?hl=en
- https://support.google.com/gemini/answer/17094710?hl=en
- https://support.google.com/gemini/answer/17094507?hl=en
- https://support.google.com/gemini/answer/17209137?hl=en
- https://support.google.com/gemini/answer/13695044?hl=en
- https://support.google.com/gemini/answer/13594961?hl=en
- https://support.google.com/googleone/answer/14534406
- https://one.google.com/about/google-ai-plans/
- https://gemini.google/subscriptions/
- https://workspaceupdates.googleblog.com/2026/10/take-actions-on-your-notebooks-from-Gemini-Notebook-directly-in-the-Gemini-app.html
- https://developers.google.com/connected-apps/mcp/server-optimization
- https://developers.google.com/identity/protocols/oauth2
- https://developers.google.com/workspace/drive/api/guides/api-specific-auth
- https://developers.google.com/apps-script/guides/services/quotas
- https://support.google.com/cloud/answer/7454865?hl=en
- https://apps.apple.com/us/app/id6737527615

Anthropic, primary:

- https://code.claude.com/docs/en/routines.md
- https://support.claude.com/en/articles/17154008-monthly-api-credits-for-max-ultra-and-team-plans
- https://support.claude.com/en/articles/11049741-what-is-the-max-plan
- https://support.claude.com/en/articles/17728952-what-is-the-ultra-plan
- https://support.claude.com/en/articles/9519189-manage-project-visibility-and-sharing (project sharing: Team and Enterprise only, from search result)
- https://support.claude.com/en/articles/16762496-share-a-chat-with-specific-people (view-only snapshot, from search result)

Third party (lower confidence):

- https://9to5google.com/2025/12/16/notebooklm-chat-history/
- https://9to5google.com/2026/04/30/gemini-notebooks-android-ios/
- https://www.edtechinnovationhub.com/news/notebooklm-adds-automatic-drive-syncing-to-keep-ai-research-sources-current
- https://www.nlmtools.com/blog/notebooklm-source-freshness-sync
- https://chromeunboxed.com/google-just-solved-geminis-biggest-research-bottleneck-with-direct-notebook-actions/
- https://www.todoist.com/help/todoist/todoist-and-ai/use-todoist-in-gemini-spark-dEb9IBNVY

## Verification

Verification date: 2026-11-14. A second agent checked each key claim against the primary page. The agent tried to prove each claim wrong. The agent sent no request to a listing portal.

### Verdicts

| # | Claim (short) | Verdict | Evidence |
|---|---|---|---|
| 1 | NotebookLM renamed to Gemini Notebook on 2026-07-16. Standalone. Full sync with the Gemini app. | Confirmed | https://blog.google/innovation-and-ai/products/gemini-notebook/notebooklm-gemini-notebook/ (dated July 16, 2026. "We're renaming NotebookLM to Gemini Notebook." "It remains a standalone product". "full cross-app syncing".) |
| 2 | Shared notebooks are not visible in the Gemini app. Notebooks with Gemini chats cannot be shared. | Confirmed | https://support.google.com/gemininotebook/answer/17003757?hl=en . The same page also says Gemini chat threads "are visible to collaborators if you share your notebook". The conflict in section 11 item 1 is real. |
| 3 | Personal account: share with up to 50 users as Viewer or Editor. An Editor can add or remove sources and notes. | Confirmed | https://support.google.com/gemininotebook/answer/16206563?hl=en |
| 4 | Drive sources sync every few minutes. 500,000 words for each source. Sheets 100k tokens. | Confirmed | https://support.google.com/gemininotebook/answer/16215270?hl=en ("Sources imported from Google Drive are auto-updated and will sync every few minutes." Also 200 MB for uploaded files and 100 slides for Slides.) |
| 5 | Google AI Pro: 300 sources in each notebook, 500 notebooks for each user. | Confirmed | https://support.google.com/gemininotebook/answer/16213268?hl=en (Notes have a separate limit of 500 for each notebook. The page says "Subject to Change".) |
| 6 | Schedules for tasks need Pro or Ultra. 50 active schedules. Triggers: time, Gmail filter, topic monitor. | Confirmed | https://support.google.com/gemini/answer/17094710?hl=en . The page names no webhook or HTTP trigger. |
| 7 | Gemini requires a manual confirmation for each write action of a custom app. | Confirmed | https://support.google.com/gemini/answer/17209137?hl=en ("Currently, Gemini requires manual confirmation for any write actions"). The word "Currently" means that this rule can change. The page names no "always allow" option. |
| 8 | Keep Activity on: chats can train models, and human reviewers read a subset. Custom apps and schedules need Keep Activity on. | Corrected (source only) | The first part is on https://support.google.com/gemini/answer/13594961?hl=en . The Privacy Hub does not say that custom apps or schedules need Keep Activity. Other pages say it: custom apps on https://support.google.com/gemini/answer/17209137?hl=en , schedules for tasks on https://support.google.com/gemini/answer/17094710?hl=en , scheduled actions on https://support.google.com/gemini/answer/16316416?hl=en . The fact stays correct. |
| 9 | Claude Code cloud scheduled tasks are available on Max. They belong to one account and are not shared. | Confirmed | https://code.claude.com/docs/en/routines.md ("available on Pro, Max, Ultra, Team, and Enterprise plans". "Scheduled tasks belong to your individual claude.ai account. They are not shared with teammates".) |
| 10 | Max gets 100 USD monthly API credit, Ultra 200 USD. Requests stop at the end of the credit. The plan is never charged. | Confirmed, with a condition | https://support.claude.com/en/articles/17154008-monthly-api-credits-for-max-ultra-and-team-plans . Requests stop only if the organization has no purchased credits and no auto-reload. Auto-reload is opt-in. Keep auto-reload off. |

Other checks:

- Max plan: "five times the Pro plan's usage every five hours and every week", 100 USD each month. Source: https://support.claude.com/en/articles/11049741-what-is-the-max-plan . Ultra: "10 times the Pro plan's usage every week", and verified Ultra accounts have no five-hour limit. Source: https://support.claude.com/en/articles/17728952-what-is-the-ultra-plan . Section 8.2 is correct.
- Scheduled actions in chats: 10 active, Keep Activity on. Confirmed on https://support.google.com/gemini/answer/16316416?hl=en .
- Correction to section 2.2: the 9to5Google sentence about private chat is the author's sentence, not a Google quote. A better primary source exists: "Chat history is retained and kept private to you." Source: https://support.google.com/gemininotebook/answer/16179559?hl=en . That page does not name shared notebooks. Check G-N1 is still necessary.
- Gemini Notebook help lists a page "Use & manage connected apps in Gemini Notebook". The agent did not find its text. It can change the answer to section 3 (custom apps in a notebook chat). Treat section 3 as "not found", not as "no".

### Calculations

- 13,132 rows at 60 words: 787,920 words. The report says about 790,000. Correct.
- 40 favorites at 1,500 to 2,500 words: 60,000 to 100,000 words. Correct.
- 200 candidates at 150 words: 30,000 words. Correct.
- 300 sources minus 5 Docs: 295. Correct.
- Max weekly usage (5 times Pro) against Ultra (10 times Pro): about one half. Correct.
- Route B estimate 27 to 66 USD against a 100 USD credit: under the credit. Correct.
- No calculation errors found.

### Weakest part of the recommendation

1. **"Chat together" is not met in full.** Each person's notebook chat is private. Only sources and notes are shared. The couple cannot read one common thread. If the owner wants one common conversation, Gemini Notebook does not give it. A saved note is the only shared output.
2. **Collaborator access to Drive sources is not known.** If the wife needs Drive access to each Doc, step 4 of section 4.3 is necessary. If a Drive source fails for her, the feed fails for her only.
3. **External services.** The owner wants few external services. F1 adds a Google Cloud project, an OAuth client and a refresh token on the Unraid server. F2 adds no Google credential on the server, but it needs one more public, token-protected Scout route. Both add a dependency on Google. Google is already in use for Gemini, so the added risk is small.
4. **Write confirmation can change.** Google says "Currently". If Google removes the confirmation, a Gemini task can write to Scout. The trigger and photo gaps stay, so the agent decision does not change.
5. **Max plan capacity is not measured.** Test G4 decides. The fallback (route B) depends on auto-reload being off, so that cost stays at 0 USD.

### Result

The recommendation stays correct with the corrected facts. No claim was refuted. The corrections change sources and wording only.
