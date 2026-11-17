Decisions D1–D7 accepted with defaults on 2026-11-17.

# Scout "AiR" rebuild: implementation plan for parallel agents

Base: `origin/rebuild/integration` @ ace8b8d (already present locally; I did not fetch, and read everything from that ref). All paths are under `C:\Users\jason\Downloads\Code\scout\`. Nothing was run or modified.

## 0. Findings that shape the plan

- **The old shared chat is welded to Planning.** `scout/scout/core/chat/**`, `jobs/chat_turn.py`, `ai/tool_adapter.py`, `ai/claude_chat.py` all import `core/plan_notes.py`. AiR is therefore built new in `scout/scout/air/`, copying what fits; the old chat is deleted, not migrated.
- **Reusable as-is:**
  - `ai/budget.py`: prices for `claude-opus-5-5` (4/20) and `claude-sonnet-5-5` (2/10), `Attempt`, `cost_usd`, `attempts_from_usage`, `record_usage`, `read_cycle`.
  - `ai/client.py` (`egress_call`) and `egress/anthropic_sdk.py`.
  - Table `ops.ai_usage` (migration 0009).
  - MCP tool functions in `mcp/tools/search.py` (`search_listings`, `search_places`, `search_events`, `nearby`), `clusters.py`, `records.py`, and `data.py` (`query_data` on role `scout_readonly`, 5 s, 200 rows).
  - `jobs/push.py`: `make_payload`, `queue_messages(conn, payload, dedupe_prefix, user_id=)`.
  - `ops.notification`, `ops.outbox` (channel `mail` exists), `ops.push_subscription`.
  - Web `lib/chat/{stream.ts,richtext.ts,RichText.svelte,RefChip.svelte}`.
- **No notification-email sender and no notifications API exist today.** Outbound mail only goes Stalwart → `smtp.mx.cloudflare.net:465`. `ops.notification` is written only by `api/photos.py`.
- **Emails cannot be usernames yet.** `auth.app_user.username` has `CHECK (username ~ '^[a-z0-9_.-]{1,64}$')` (0003) and `auth/routes.py:69` has `max_length=64`. Only `scout_app` can read schema `auth`, so the worker cannot look up an address.
- **Photo limits for researchers.** `api/photos.py` signs photo URLs only for listings passing `listings.detail_filter` (600k–1M, 3–6 bd, 2,500–4,000 sqft). Agent-purpose URLs are capped at 2,500/day by the img Worker. "Review every photo" is bounded by both.
- **Listing markers** cluster today in `web/src/lib/map/layers/listings.ts` (`cluster: true`, `CLUSTER_MAX_ZOOM = 13`), with a cluster click handler in `MapView.svelte`.
- **E2E needs no backend.** `web/e2e/server.py` serves the build only; specs mock `/api/*` with Playwright routes. Web streams can build against the contracts below.
- **CI test pickup:** `tests/app` → job `app-db`; `tests/jobs` → job `worker`; plain `pytest` → job `python`; `web/unit/**/*.test.ts` → `web-unit.sh`; `web-e2e` runs `web/e2e/run.sh`.
- **Highest migration is `1130_clu_02_cluster_groups.sql`.**
- **Project rules that still apply** (CLAUDE.md): only `scout/scout/egress/` imports HTTP clients (E-2); no `{@html}`; each new table needs owner `scout_owner`, comments on table and every column, and grants for five roles; dependencies must be ≥ 7 days old (this plan adds none).

## 1. Decisions for the coordinator (plan assumes the default)

| # | Question | Default assumed |
|---|---|---|
| D1 | `send_to_scout`, the parser and submissions exist to feed the Scouting plan. Delete them? | Delete the tool, `jobs/submission_parse.py`, `core/submission_handlers.py`, `ai/parser.py`. Keep tables `core.submission*` and a trimmed `core/submissions.py`, because `connectors/events_maintain.py` calls `refresh_state`. `/mcp` becomes read-only. |
| D2 | Cloud-agent stack (`/mcp/agent`, `jobs/agents_*`, candidates, `scout-agents/`): remove? | Keep untouched in this change; only cut its chat ties. Remove in a follow-up. |
| D3 | "HTTP fetch tool": own fetcher or Anthropic's? | Anthropic server tools `web_search_20260209` + `web_fetch_20260209` with `blocked_domains` = the portal deny list. They run on Anthropic's network, so the home IP is never used and no egress allowlist change is needed. |
| D4 | Old chat threads, plan notes, journal, mail data | Dropped with no export. Coordinator runs `ops.db_backup` before deploy. |
| D5 | Cloudflare send path | REST through `EgressHttpClient` (`api.cloudflare.com`, account "email/sending/send" endpoint). I could not confirm the exact path or that the existing `scout-mail-relay` token works for REST from the repo; the S4 agent must verify against current Cloudflare docs. Fallback: SMTPS 465 with user `api_token`, the path Stalwart uses today. |
| D6 | Main AiR thread: per user or shared? | Main thread per user; File threads shared by both users. |
| D7 | Docs | S1 appends "Decisions of 2026-11-17" to `docs/rebuild/OWNER-DECISIONS.md`. It supersedes the Mail, Shared AI chat and "chat never requests Opus" sections. CLAUDE.md edits are left to the owner. |

## 2. Streams, ownership, migration numbers

| Stream | Scope | Migrations |
|---|---|---|
| PR-0 Scaffold | Extension hooks and web stubs. One small PR, merged first. | none |
| S1 Purge | Backend, ops and DB deletion of Planning, Compare, Mail and old chat; Stalwart ops files | 1200–1219 |
| S2 Shell | Web shell, nav removal, Profile popup, page frame, web route purge, e2e harness | none |
| S5 Map | Map page, pills, markers, Saved Areas (web and backend) | 1220–1239 |
| S4 Files | Files, review, notifications, Cloudflare email sender (backend and `lib/files`) | 1240–1259 |
| S3 AiR | AiR chat, tools, researcher jobs, spend cap (backend and `lib/air`) | 1260–1279 |
| Integration (coordinator) | `scout_readonly` grants and `scout/db/readonly-tables.txt` for new tables | 1290–1299 |

Ownership rules (no file has two owners):

- **Registration files** `api/app.py`, `jobs/tasks.py`, `jobs/runtime.py`, `jobs/queue.py`: PR-0, then S1 only. Other streams register through the PR-0 hooks and never touch them.
- **`scout/db/readonly-tables.txt`:** S1 removes lines; the coordinator adds new tables in 1290. S3, S4 and S5 do not touch it. AiR's `sql_query` cannot read Files or saved areas until then.
- **Ops and CI files:** `scout/ops/compose.yml`, `scout/ops/env/*.example`, `scout/ops/ci/local-ci.sh`, `scout/ops/local/ci-poll.sh`, `scout/pyproject.toml`, `scout/uv.lock` belong to S1.
- **`scout/web/package.json` and lock:** S5.
- **`ai/budget.py`:** S3. S1 must not edit it.
- **`auth/routes.py`:** S4.
- **Existing web files:**
  - S5 owns `routes/+page.svelte`, `lib/map/**`, `lib/listing/**`, `lib/place/**`, `lib/cluster/**`, `lib/search/**`, `lib/drive/**`, `lib/components/DetailPanel.svelte`, `lib/prefs.ts`, `lib/scope/**`, and deletes `lib/plan/**` and `lib/mail/**`.
  - S2 owns every other existing file under `web/src`, plus `e2e/helpers.ts`, `e2e/server.py`, `e2e/fixture.py`, `e2e/playwright.config.ts`.
- **E2E specs:**
  - S5: `map`, `listing`, `places`, `clusters`, `drive`, `area-report`, `portal-links`, new `saved-areas.spec.ts`.
  - S3: new `air.spec.ts`. S4: new `files.spec.ts`.
  - S2: all others.
- **Importer rule:** the owner of a file removes its dead imports; a directory is deleted only after its importers are gone. This fixes the merge order.

**Merge order:** PR-0 → S2 → S5 → S4 → S3 → S1 → integration migration. All five streams start right after PR-0; S2–S5 code against the contracts and stubs. S1 can be reviewed early but merges last.

- S2 before S5: S2 deletes `/plan` and `/mail` routes, then S5 can delete `lib/plan` and `lib/mail`.
- S4 before S3: S3 calls `scout.core.files` and `scout.notify`, and its migration has an FK to `core.file`.
- S1 last: after S2 and S5 the web no longer calls `/api/plan/*` or `/api/mail/*`.

## 3. Shared contracts (frozen in PR-0)

### 3.1 Backend extension hooks (PR-0)

- `scout/scout/api/extensions.py`: `ROUTER_MODULES = ("scout.api.saved_areas", "scout.api.files", "scout.api.notifications", "scout.api.air")`.
  - `include_extensions(app)` skips a module when `importlib.util.find_spec` is None; otherwise includes `module.router`.
  - An optional `async shutdown(app)` on the module is awaited in the lifespan `finally` (for SSE).
  - Called in `create_app` before the SPA mount.
- `scout/scout/jobs/extensions.py`: `TASK_MODULES = ("scout.notify.jobs", "scout.air.jobs")`.
  - Optional `register_tasks(bp)` is called from `tasks.build_blueprint`.
  - Optional `async tick(pool, app, egress)` is appended in `runtime._maintenance_step`.

### 3.2 Web stubs (PR-0 creates; owner afterwards)

- `lib/air/AirDock.svelte` (no props) and `lib/air/AirThread.svelte` (`{ fileId?: number; compact?: boolean }`): S3.
- `lib/files/FilesDrawer.svelte` (no props) and `lib/files/files.svelte.ts` exporting `filesStore { openId: number|null; open(id); close(); refresh() }`: S4.
- `lib/notify/notify.svelte.ts` exporting `notify { unread: number; load() }`: S4.
- `lib/text/RichText.svelte` and `lib/text/richtext.ts`: copies of `lib/chat/RichText.svelte` and `richtext.ts` (safe markdown, no `{@html}`). Frozen; any stream may import.
- `lib/scope/scope.svelte.ts`: S5.

```ts
export interface MapScope {
  mode: 'view' | 'saved_area' | 'all';          // UI default: 'saved_area' if one is selected, else 'view'
  bounds: [number, number, number, number] | null; // west, south, east, north
  zoom: number | null;
  saved_area_id: number | null; saved_area_name: string | null;
  visible_listing_ids: number[];                 // filtered listings in bounds, max 500
  visible_listing_total: number;
  layers: string[];                              // 'listings','campgrounds','events','cat:<key>','clusters'
  filters: Record<string, unknown>;              // ListingFilters of lib/listing/filters.ts
  selected: { type: 'listing'|'place'|'event'|'cluster'; id: number|string } | null;
}
export const mapScope: { current: MapScope; set(p: Partial<MapScope>): void; snapshot(): MapScope };
export const mapCommands: { flyTo(c: CameraRequest): void; selectListing(id: number): void;
                            on(fn: (cmd) => void): () => void };
```

The web sends `mapScope.snapshot()` with every AiR message. The server stores it on the message. Tools take a simple `scope: "view" | "saved_area" | "all"` argument that the server resolves from that snapshot. The system prompt rules are: "this area" or "in view" → `view`; otherwise `saved_area` when one is selected; "all areas" → `all`.

### 3.3 Saved Areas API (S5)

| Method and path | Request | Response |
|---|---|---|
| `GET /api/saved-areas` | | `{areas:[{id,name,bounds:[w,s,e,n],geometry,source:'bounds'|'drawn',listing_count,created_by}]}` |
| `POST /api/saved-areas` | `{name, bounds:[w,s,e,n]}` or `{name, geometry:<GeoJSON Polygon>}` | 201 area; 409 on duplicate name |
| `PATCH /api/saved-areas/{id}` | `{name?, bounds?|geometry?}` | area |
| `DELETE /api/saved-areas/{id}` | | 204 (soft delete) |
| `GET /api/saved-areas/{id}/listing-ids` | | `{ids:[...]}` |

Python for S3: `scout.core.saved_areas.list_areas(conn)`, `get_area(conn, id) -> dict|None`, `listing_ids(conn, id) -> list[int]`.

### 3.4 Files, review and notifications API (S4)

| Method and path | Request | Response |
|---|---|---|
| `GET /api/files?q=&listing_id=&status=active` | | `{files:[{id,title,kind,listing_id,saved_area_id,excerpt,created_by,updated_at,review:{id,state,reviewer_user_id,requested_by}|null,unread}]}` |
| `POST /api/files` | `{title,kind:'house'|'neighborhood'|'research'|'note',listing_id?,saved_area_id?,body_md?}` | 201 `{file}` |
| `GET /api/files/{id}` | | `{file:{...,body_md,version},notes:[{author_user_id,body,updated_at}],review,comments:[{id,author_user_id,body,created_at}]}`; marks seen |
| `PATCH /api/files/{id}` | `{version,title?,body_md?,status?}` | `{version,updated_at}`; 409 `{version,body_md}` on a stale version |
| `DELETE /api/files/{id}` | | 204 (soft) |
| `PUT /api/files/{id}/notes/mine` | `{body}` | `{updated_at}` (one note per user per file) |
| `POST /api/files/{id}/review` | `{reviewer_user_id,note?}` | 201 `{review}`; notifies the reviewer |
| `POST /api/files/{id}/review/done` | | `{review}`; notifies the requester |
| `POST /api/files/{id}/comments` | `{body}` | 201 `{comment}`; notifies the other party |
| `GET /api/users` | | `{users:[{id,display_name}]}` (roles admin and member only) |
| `GET /api/notifications?unread=1` | | `{items:[{id,kind,title,body,link,created_at,read_at}],unread_count}` |
| `POST /api/notifications/read` | `{ids:[...]}` or `{all:true}` | `{unread_count}` |

Python for S3:

- `scout.core.files.create_file(conn, *, title, kind, body_md, actor, listing_id=None, saved_area_id=None, source_run_id=None) -> int`
- `update_file(conn, file_id, *, actor, title=None, body_md=None, append_md=None) -> int` (returns the version)
- `get_file(conn, file_id) -> dict|None`
- `list_files(conn, *, q=None, limit=50) -> list[dict]`
- `scout.notify.send(conn, *, user_id, kind, title, body, link, dedupe_key, channels=("inbox","push","email")) -> None`

`actor` is `"user:<id>"` or `"air"`. A File deep link is `/?file=<id>`; `FilesDrawer` reads the parameter.

### 3.5 AiR API (S3)

| Method and path | Request | Response |
|---|---|---|
| `GET /api/air/thread?file_id=` | | `{thread:{id,kind:'main'|'file',file_id},messages:[Msg],runs:[Run],spend:Spend}`; creates the thread lazily |
| `POST /api/air/threads/{id}/messages` | `{text(1..4000),scope:MapScope,client_id}` | 202 `{message:Msg,reply_id}`; 402 `{error:'cap_reached',spend}` |
| `GET /api/air/threads/{id}/messages?after=<id>` | | `{messages}` (poll fallback) |
| `GET /api/air/threads/{id}/events` (SSE, `Last-Event-ID`) | | events `delta {reply_id,seq,text}`, `message {message}`, `run {run}`, `file {file_id,title}`, `spend {spend}` |
| `POST /api/air/threads/{id}/clear` | | 204; starts a new context, history stays visible |
| `GET /api/air/runs/{id}` and `POST /api/air/runs/{id}/cancel` | | `{run}` |
| `GET /api/air/spend` | | `Spend` |

- `Msg = {id,role:'user'|'air'|'event',author_user_id,body,state:'streaming'|'done'|'failed'|'cap_reached',refs:[{type:'listing'|'file'|'run'|'place'|'event',id,label}],created_at}`
- `Run = {id,kind,task,state:'queued'|'running'|'done'|'failed'|'cancelled'|'cap_reached',progress:{done,total},estimate_usd,spent_usd,file_id,error}`
- `Spend = {cap_usd,spent_usd,reserved_usd,period_start,resets_on,paused}`

### 3.6 Job types (S3, registered through `scout.air.jobs.register_tasks`)

| Task | Queue | Lock | Args |
|---|---|---|---|
| `scout:air.turn` | `interactive` | `air-thread:<id>` | `{thread_id, reply_id}` |
| `scout:air.research` | `default` | `air-run:<id>` (also the queueing lock) | `{run_id}` |

Tick `scout.air.jobs.tick`: fail runs stale for more than 30 min, release reservations older than 15 min, prune `ops.air_event` older than 24 h.

Tick `scout.notify.jobs.tick` (S4): send `ops.outbox` rows with channel `mail`.

### 3.7 AiR tool list

All tools are strict, `tool_choice: auto` (Sonnet 5.5 and Opus 5.5 reject forced tool choice), 20 tools or fewer.

| Tool | Signature | Backed by |
|---|---|---|
| `list_listings` | `(scope, min_price=0, max_price=0, min_beds=0, min_baths=0, min_sqft=0, status="", limit=50, offset=0)` → `{total, rows:[{id,address,city,price,beds,baths,sqft,status,lat,lon,photo_count,url}]}` | `search_listings` core; `view` uses `visible_listing_ids` first, then bounds |
| `get_listing` | `(listing_id)` | `mcp/tools/records.get_record` |
| `get_listing_photos` | `(listing_id, max=40)` → image blocks plus `{index,key}` | `api/photos.agent_proxy_url`, passed as URL image sources. Researcher only; chat gets counts only. |
| `list_places` | `(scope, category="", q="", limit=50)`; campgrounds are `category="campground"` | `search_places` |
| `list_events` | `(scope, date_from="", date_to="", limit=50)` | `search_events` |
| `get_clusters` | `(scope, rule="")` | `mcp/tools/clusters.py` |
| `list_saved_areas` | `()` | `core.saved_areas` |
| `list_files` / `get_file` | `(q="")` / `(file_id)` | `core.files` |
| `create_file` | `(title, kind, body_md, listing_id=0, saved_area_id=0)` → `{file_id}` | `core.files.create_file(actor="air")` |
| `update_file` | `(file_id, title="", body_md="", append_md="")` | `core.files.update_file` |
| `describe_data` / `sql_query` | `(table="")` / `(sql)` | `mcp/tools/data.py` + `explorer/console.run_query`, role `scout_readonly` |
| `web_search`, `web_fetch` | Anthropic server tools (D3), `max_uses` 5 in chat, 20 for researchers | |
| `start_research` | `(kind:'photo_review'|'listing_eval'|'area_research', task, scope, listing_ids=[], file_title="")` → `{run_id, listings, estimate_usd}` | chat only |
| `get_research_status` | `(run_id)` | chat only |

In a File thread the system turn carries the File id, title and body. `update_file` defaults to that File.

## 4. Stream details

### PR-0 Scaffold (coordinator or the S1 agent)

- **Create** the files of 3.1 and 3.2. Add three hook lines in `api/app.py`, `jobs/tasks.py`, `jobs/runtime.py`.
- **Tests:** `scout/tests/app/test_extensions_unit.py` (a missing module is skipped; a present module is included).
- **Done when** `python.sh`, `web.sh` and `web-unit.sh` are green and behaviour is unchanged.

### S1 Purge: backend, ops, DB

**Goal:** no Planning, Compare, Mail or old-chat code or tables remain; Stalwart is gone from the ops files; the worker can mount a Cloudflare email token.

**Delete (Python)**

- Mail:
  - `scout/scout/mail/**`
  - `api/{mail,mail_ai,mail_compose,mail_events,mail_links,content}.py`
  - `egress/{mail_events,mail_jmap,mail_smtp}.py`
  - `jobs/{mail,mail_alerts}.py`
  - `connectors/{alert_mail,alert_mail_parsers}.py`
  - `mcp/tools/mail.py`
- Compare: `api/compare.py`, `core/compare.py`, `mcp/compare_tools.py`, `connectors/market_files.py`, `scout/data/market/`.
- Planning and old chat:
  - `api/{plan,profile,threads,events,chat_cards,cloud_jobs}.py`
  - `core/{plan_notes,plan_context,plan_map,preferences,profile}.py`, `core/chat/**`
  - `ai/{claude_chat,chat_budget,chat_provider,tool_adapter,journal,journal_budget}.py`, `ai/prompts/{chat_system,journal_system}.md`
  - `jobs/{chat_turn,journal,push_rules}.py`
  - `mcp/tools/{plan,threads,preferences}.py`, and `mcp/prompts.py` if it only serves the plan prompts
- D1: `mcp/tools/send_to_scout.py`, `jobs/submission_parse.py`, `core/submission_handlers.py`, `ai/parser.py`, `ai/prompts/parser_system.md`.
- Contracts: `scout/contracts/{chat-events.md,mail-edge-object.json,mail-relay.json}`.

**Edit (Python)**

- `api/app.py`: drop routers, `content` state, `events.shutdown`.
- `web/security.py`: drop `content_host`.
- `jobs/runtime.py`: drop the mail queue, timer, listener, `MailWatch`, `cards_tick`, `journal_tick`, `push_rules_tick`, and the `market_files` entry in `CONNECTOR_MODULES`.
- `jobs/tasks.py`, `jobs/queue.py` (mail blueprint), `jobs/recovery.py` (`recover_submissions`).
- `jobs/push.py`: remove `mail_payload`, `mail_summary_payload`, `mail_held_payload`. Keep `make_payload` and `queue_messages` signatures unchanged.
- `mcp/server.py`, `mcp/instructions.py`, `mcp/tools/read_tools.py` (name sets).
- `mcp/tools/base.py`: remove `direct_plan_notes` and `add_plan_notes`. `mcp/tools/records.py` and `rows.py`: remove `plan_notes` fields.
- `auth/client_kind.py`: inline a minimal `Actor`.
- `core/submissions.py`: trim; remove the `MAIL_READ_SQL` import.
- `api/settings_ai.py`: remove `chat_budget`.
- `core/links.py`, `api/deeplinks.py`: remove note and thread links. `auth/oauth_config.py`: remove scope `mail:read`.
- Cut chat ties in the agent stack: `jobs.agent_job_watch` thread columns and any `core/chat/cloud_jobs` callers.

**Ops**

- Delete: `scout/ops/mail/**`, `ops/host/mail-egress.sh`, `ops/db/init/20-stalwart.sql`, `ops/env/mail.env.example`, `ops/cloudflare/mail-edge/**`, `ops/cloudflare/img-proxy/lib/mail.js` with its test and route.
- Delete CI scripts: `ops/ci/{mail,mail-api-live,mail-ingest,mail-ingest-live,mail-alerts,mail-edge,check-mail-addresses,plan-db-tests,chat-db-tests,submissions-db-tests}.sh`.
- Delete: `ops/tests/{mail-egress-test,mail-relay-test}.sh`, `ops/tests/owner/{mail_checks,chat_gates_eval}.py`, and the runbooks `mail*.md`, `ch-4-chat-ai.md`, `chat-*.md`, `journal*.md`, `mcp-thread-tools.md`, `sub01-parser.md`, `market-files.md`.
- Edit `compose.yml`: remove service `mail` and networks `mail-app`, `mail-ingest`, `mail-out`. Add worker secret `cf_email_token` (file `${SCOUT_SECRETS_DIR}/cf_email_token`).
- Edit `ops/env/{app,worker}.env.example`: remove mail keys; add `SCOUT_CF_ACCOUNT_ID`, `SCOUT_MAIL_FROM`, `SCOUT_CF_EMAIL_TOKEN_FILE`.
- Edit `local-ci.sh` and `ci-poll.sh` (`DB_JOBS`, the `mail-edge` case); check `ops/local/local-up.sh` and `ops/backup/*`.
- New runbook `ops/runbooks/stalwart-teardown.md` for the coordinator: stop and remove the container, drop database `stalwart`, remove the appdata mail dir, remove the Email Routing catch-all and Worker `scout-mail-edge`, R2 bucket `scout-mail-inbound`, and the `mail-out` firewall rules. Keep the Email Sending domain.

**Migration `1200_purge_plan_mail_compare.sql`** (drop in FK order)

1. `ops.chat_push_held`, `ops.chat_push_window`, `ops.chat_push_cursor`, `core.chat_turn`, `ops.chat_event`, `ops.chat_presence`, `core.chat_read`.
2. `core.journal_entry`, `core.preference_item`.
3. The FK columns and constraints that 0840 added on other tables (`agent_job_watch_thread_fk`, `agent_job_watch_message_fk`, `ai_usage_message_fk`, index `ai_usage_message_ix`), and the `UPDATE` grant of 0970.
4. `core.chat_message`, `core.chat_thread`.
5. `core.scouting_note_link`, `core.scouting_note`, `core.note_topic`.
6. `core.mail_link`, `core.mail_alert_item`, `ops.mail_alert_state`, `ops.mail_ai_keyword`, `ops.mail_ai_policy`, `ops.mail_image_sender`, `ops.mail_send`, `ops.mail_ingest_state`, `ops.mail_alert_sender`, `ops.mail_ingest`, `ops.mail_accounts`.
7. `core.market_stat`. Keep `core.metric_def` and `core.area_metric`, which the heat and Census code uses.
8. Delete matching rows in `ops.setting` (`mail.%`, `chat.%`, journal), `jobs.provider`, `jobs.schedule`, and pending `ops.outbox` rows with channel `mail`.

Leave the `ops.ai_usage` feature CHECK alone; S3 widens it. Follow whatever `scout/ops/ci/migrations.sh` requires for `-- migrate:down`. Update `scout/db/readonly-tables.txt` (lines for `core.market_stat`, `core.note_topic`, `core.scouting_note*`, `core.journal_entry`, `core.preference_item`).

**Tests**

- Delete:
  - `tests/{mail,mailrelay,plan,chat,submissions}/**`
  - `tests/app/test_{ch2,ch3,ch5,ch6,ch6b,ch7,ch8,ch9,ch10}*`, `test_cmp01_compare_db.py`, `test_jrn02_*`, `test_m5a*`, `test_m6*`, `test_m7a*`, `test_m8a*`, `test_m9*`, `test_m10*`
  - `tests/core/{test_ch2_threads_unit,test_ch9_plan_map_unit}.py`
  - `tests/connectors/{test_m9_alert_parsers_unit,test_market_files_unit}.py`
  - `tests/db/{test_ch0_migration,test_ch_1_migration,test_jrn_01_migration}.py`
  - `tests/jobs/{test_m3_mail_job,test_m8a_mail_listener_db,test_m9_alert_job,test_ch10_push_rules_unit}.py`
  - `tests/ci/test_mail_edge_sync_addresses.py`
- Fix:
  - `tests/app/test_mcp02_{tools_db,unit}.py` (tool sets, `plan_notes`), `tests/mcp/{prompt_set.yaml,test_prompt_set.py}`
  - `tests/jobs/{test_runtime,test_push_unit,test_m8b_native_push_unit}.py`, `tests/egress/test_m8b_native_push_db.py`
  - `tests/app/{test_app_db,test_security_unit,test_spa_static,test_dl01_*,test_ag_12_db,test_oauthui_*}.py`
  - `tests/db/test_migration_files.py`, `tests/fast_migrations.py`
- Add `tests/db/test_purge_migration.py`: dropped tables are absent and kept tables are intact.

**Done when** the full `local-ci.sh` is green with the reduced job list; `grep -rE "scout\.mail|plan_notes|core\.chat|compare" scout/scout` is empty; `docker compose config` shows db, app, migrate and worker only; the image builds and the E-3 check passes.

### S2 Shell: web

**Goal:** no nav bar; the map is the only main view; a Profile popup holds Profile, Feed, Admin and Theme; secondary pages have Cancel/OK that return to the map.

**Files**

- Delete: `lib/components/NavBar.svelte`, `routes/{plan,mail,compare}/**`, `routes/settings/ai/mail/**`, `lib/chat/**`, the note and thread deep-link pages under `routes/(links)/{n,s}` (confirm what `s/[id]` is first), and the e2e files `plan.spec.ts`, `threads.spec.ts`, `mail.spec.ts`, `mail-html.spec.ts`, `mail-links.spec.ts`, `compose.spec.ts`, `hostile_dump.py`.
- Create:
  - `lib/shell/ProfileMenu.svelte`: avatar button with unread badge from `notify.unread`; popup with Profile, Feed, Admin, a Theme picker (Light, Dark, System via `theme.set`), Notifications list, Log out. The logout logic moves here from NavBar.
  - `lib/shell/PageFrame.svelte`: title, Cancel and OK. Both `goto('/')`; OK first awaits an optional `onok`.
  - `routes/profile/+page.svelte`: content of `routes/admin/profile`; the old path redirects.
- Edit:
  - `routes/+layout.svelte`: on `/` render `<AirDock/>` and `<ProfileMenu/>` plus content; on every other route render `PageFrame` full-screen with no dock. Layout CSS drops `--nav-h` and `--rail-w` in favour of a dock width variable that `AirDock` sets.
  - `routes/admin/+layout.svelte` (tabs Settings, Data, Jobs), `routes/feed/+page.svelte`, `routes/admin/settings/+page.svelte` (remove mail and chat settings; AI cost reads `GET /api/air/spend`).
  - `lib/components/Login.svelte` (label "Email"), `lib/push/PushSettings.svelte` (remove mail toggles), `lib/links/deeplink.ts`, `service-worker/index.ts` (comment and badge wording only), `lib/pwa/shell-paths.ts` if paths change.

**Tests**

- Rewrite `e2e/shell.spec.ts`: no `nav[aria-label=Main]`; popup items; theme switch; Feed, Admin and Profile each open and Cancel/OK return to `/`; badge from a mocked `/api/notifications`.
- Update `e2e/{links,candidates,jobs,oauth-clients,totp,output,criteria,pwa}.spec.ts` and `e2e/helpers.ts` for the new shell.
- Keep `unit/pwa/shell-paths.test.ts` green.

**Done when** `web.sh`, `web-unit.sh` and `web-e2e` are green; no `href` to `/plan`, `/mail` or `/compare` remains in the files S2 owns.

### S5 Map: pills, markers, Saved Areas

**Goal:** Zillow-style markers, the layer-driven pill bar, Saved Areas, and a live `mapScope`.

**DB `1220_saved_areas.sql`:** `core.saved_area`

- Columns: `id`, `user_id int NULL REFERENCES auth.app_user`, `name text CHECK (1..60)`, `geom geography(Polygon,4326) NOT NULL`, `source text CHECK IN ('bounds','drawn','seed')`, `sort int`, `created_at`, `updated_at`, `deleted_at`.
- Unique index on `lower(name) WHERE deleted_at IS NULL`; GIST index on `geom`.
- Seed two rows, "Utah" and "Boise", from the `REGIONS` views in `lib/map/config.ts`, so the old quick views survive as Saved Areas.

**Backend:** create `scout/scout/core/saved_areas.py` and `scout/scout/api/saved_areas.py` (contract 3.3). Listing ids use `ST_Covers` on `core.listing`, the same shape as `/api/areas/{id}/listing-ids` in `api/listing_ui.py`.

**Web: pill bar** (`routes/+page.svelte`)

- Row 1, left to right: Drive, then the `SavedAreas` dropdown, then `SearchBox`.
- Row 2: one pill for each layer that is on in Layers (Listings (n), Campgrounds (n), Events (n), each place category, Clusters, Price heat, optional layers), then the Layers pill.
- Clicking a pill opens that layer's filter popover:

| Pill | Popover |
|---|---|
| Listings | existing `FilterSheet` |
| Events | the date window, moved out of `LayerSheet` |
| A place category | hide closed |
| Clusters | existing `lib/map/Clusters.svelte` controls |
| Price heat | measure |

- Each popover has "Hide layer". New `lib/map/layers/LayerPill.svelte`.
- `LayerSheet.svelte` and `groups.ts` become the only place to turn a layer on or off; add rows for Listings, Campgrounds, Clusters, Heat and optional layers. The layer set does not change.
- Remove the standalone Filters chip, the Plan notes chip, the Utah/Boise segment, `REGIONS` use, and all `planNotes` and `lib/plan` code in `+page.svelte`, `MapView.svelte`, `lib/map/types.ts` (`plan_notes` selection) and `DetailPanel.svelte`. Delete `lib/map/layers/planNotes.ts`.
- Remove mail links from `lib/listing/ListingPanel.svelte` and `lib/place/PlaceCard.svelte`; then delete `lib/plan/**` and `lib/mail/**` and drop mail-only packages from `package.json`.
- Mount `<FilesDrawer/>` at the right edge of `.wrap`.

**Web: Saved Areas** (`lib/map/SavedAreas.svelte`, `lib/map/savedAreas.ts`)

- The dropdown lists areas. A click fits the bounds and selects the area (persisted in `localStorage` key `scout.savedArea`).
- "None" clears the selection. "Save current view…" and "Draw area…" both prompt for a name. Rename and delete per row.
- `lib/map/draw.ts`: click to add vertices, double-click to close, on a GeoJSON source. No new dependency.
- The selected area's outline is drawn on the map.

**Web: markers** (`lib/map/layers/listings.ts`)

- Source with `cluster: false`. Remove `listings-clusters`, `listings-cluster-count`, `CLUSTER_MAX_ZOOM`, and the `getClusterExpansionZoom` branch in `MapView.svelte`.
- `listings-dots`: circle, all zooms, no label, radius `interpolate(zoom: 6→1.5, 9→3, 12→5, 15→7)`, favourites gold.
- `listings-price`: symbol from `PRICE_ZOOM = 12.5`, price pill using a stretchable image added with `map.addImage` and `icon-text-fit: both`, `text-allow-overlap: false`, `symbol-sort-key` with favourites first. A collided pill falls back to its dot.
- Same-point stacks keep their count badge from `PRICE_ZOOM`.

**Web: scope**

- On `moveend` (250 ms debounce) and on filter, layer or selection change, call `mapScope.set(...)`. Compute `visible_listing_ids` in JS from `shown` and the bounds.
- Subscribe to `mapCommands`.
- Persist the camera in `sessionStorage` key `scout.camera` so returning from a page restores the map.

**Tests**

- Python: `tests/app/test_saved_areas_db.py` (CRUD, duplicate name 409, bounds→polygon, listing ids, both users see the areas); `tests/db/test_saved_areas_migration.py`.
- Web unit: `unit/map/listings.test.ts` (no cluster flag, zoom radius stops, stack ranks), `unit/map/savedAreas.test.ts`, `unit/scope/scope.test.ts` (visible ids cap, mode default).
- E2E:
  - Rewrite `map.spec.ts`: no cluster layer while zoomed out; dots have no price below `PRICE_ZOOM`; pills above it; pills follow Layers; a pill opens its filter; no Plan notes chip; Drive is left of Saved Areas.
  - New `saved-areas.spec.ts`: save the view, select, zoom, rename, delete.
  - Fix `listing`, `places`, `clusters`, `drive`, `area-report`, `portal-links` specs.

**Done when** `web.sh`, `web-unit.sh`, `web-e2e`, `app-db` and `migrations` are green; `window.__scoutMap.map.getLayer('listings-clusters')` is undefined; `mapScope.current` updates on pan.

### S4 Files, review, notifications, email

**Goal:** the right-side Files drawer with autosave, review flagging and comments; in-app, push and email notification; the Cloudflare sender.

**DB `1240_files.sql`**

- `core.file`: `id`, `title text CHECK (1..120)`, `kind`, `listing_id bigint NULL REFERENCES core.listing`, `saved_area_id bigint NULL`, `body_md text NOT NULL DEFAULT '' CHECK (length ≤ 200000)`, `created_by text`, `created_by_user_id int NULL`, `updated_by text`, `source_run_id bigint NULL`, `status text CHECK IN ('active','archived')`, `version int NOT NULL DEFAULT 1`, `created_at`, `updated_at`, `deleted_at`.
- `core.file_note`: `file_id`, `author_user_id`, `body`, `updated_at`; primary key `(file_id, author_user_id)`.
- `core.file_review`: `id`, `file_id`, `requested_by`, `reviewer_user_id`, `note`, `state 'open'|'done'`, `created_at`, `done_at`; one open review per file.
- `core.file_comment`: `id`, `file_id`, `review_id NULL`, `author_user_id`, `body`, `created_at`.
- `core.file_seen`: `file_id`, `user_id`, `seen_at`.

**DB `1241_user_contact.sql`**

- Widen the `auth.app_user.username` CHECK to accept an email (`^[a-z0-9_.+@-]{1,254}$`).
- `ops.user_contact`: `user_id` PK, `email`, `notify_email bool`, `notify_push bool`. The worker can SELECT it; it has no right on schema `auth`.
- Backfill from `auth.app_user` rows whose username contains `@`. The coordinator seeds the two users; no address goes in the repo.
- Provider row `cloudflare-email` (host `api.cloudflare.com`, account email path prefix, `enabled false`).

**Backend (create)**

- `scout/scout/core/files.py`, `scout/scout/api/files.py`, `scout/scout/api/notifications.py`.
- `scout/scout/notify/__init__.py` (`send`: writes `ops.notification`, calls `push.queue_messages(..., user_id=)`, inserts an `ops.outbox` row with channel `mail` and the address resolved from `ops.user_contact`).
- `scout/scout/notify/jobs.py` (`tick`: claim outbox mail rows, send, back off, mark dead after 24 h).
- `scout/scout/egress/cf_email.py`: `async send_email(egress, *, token, account_id, sender, to, subject, text) -> None` through `EgressHttpClient`, provider `cloudflare-email`. It reads `SCOUT_CF_EMAIL_TOKEN_FILE`; a missing token holds the rows and logs once.
- Edit `auth/routes.py`: username `max_length=254`; keep the address in sync into `ops.user_contact`.

Notification kinds: `file.review_requested`, `file.review_done`, `file.comment`; S3 adds `air.run_done`. Push payloads go through `push.make_payload(title, body, "/?file=<id>", tag)`. The email is plain text with the same title, body and absolute link.

**Web (`lib/files/**`)**

- `FilesDrawer.svelte`: collapsible right drawer, about 340 px on desktop and a bottom sheet on phone. Tile grid from `GET /api/files`, search box, "New File".
- Tile: title, kind, excerpt, review flag, unread dot.
- `FileView.svelte`: opens over the drawer at full screen height with a back button. Inline-editable title, `body_md` editor with a `lib/text/RichText` preview, "My notes" textarea, and the other user's note read-only.
- Autosave: 800 ms debounce, `PATCH` with `version`; on 409, reload and show "Updated by …". Save-state text "Saved" or "Saving…".
- "Flag for review" (reviewer pick from `/api/users`), comments list and box, "Mark reviewed".
- Expandable `<AirThread fileId compact/>`.
- `files.svelte.ts` (store and API), `notify.svelte.ts` (60 s poll plus refresh on focus). `?file=<id>` opens the File on load.

**Tests**

- Python:
  - `tests/app/test_files_db.py`: CRUD, version conflict, note upsert, review lifecycle, comment notifies the other user, unread, soft delete.
  - `tests/app/test_notifications_db.py`.
  - `tests/jobs/test_notify_email_db.py`: outbox to sender with a mock egress transport; missing token holds the rows; retry and dead.
  - `tests/egress/test_cf_email_unit.py`: request shape; the token is never logged.
  - `tests/app/test_login_email_db.py`: email username login.
  - `tests/db/test_files_migration.py`.
- Web: `unit/files/autosave.test.ts`; `e2e/files.spec.ts` (drawer tiles, open and back, title edit autosaves, note autosaves, flag for review shows the badge to the other user through a mocked `/api/notifications`, comment).

**Done when** `python`, `app-db`, `worker`, `migrations`, `egress`, `web`, `web-unit` and `web-e2e` are green, and the E-2 check passes (HTTP only in `egress/cf_email.py`).

### S3 AiR: chat, tools, researchers, spend cap

**Goal:** the AiR dock replaces the nav; Sonnet chat with tools; Opus researcher runs in the worker queue; a hard 100 USD monthly cap.

**DB `1260_air.sql`**

- `core.air_thread`: `id`, `kind 'main'|'file'`, `owner_user_id NULL`, `file_id NULL REFERENCES core.file ON DELETE CASCADE`, `summary`, `context_from_message_id`, timestamps. Unique main thread per user; unique thread per file.
- `core.air_message`: `id`, `thread_id`, `role`, `author_user_id`, `body`, `state`, `scope jsonb`, `refs jsonb`, `run_id`, `client_id`, `created_at`, `finished_at`. Unique `(thread_id, client_id)`.
- `core.air_run`: fields of `Run` in 3.5, plus `thread_id`, `requested_by_user_id`, `scope jsonb`, `listing_ids bigint[]`, timestamps.
- `core.air_run_item`: `run_id`, `listing_id`, `state`, `result jsonb`, `cost_usd`; primary key `(run_id, listing_id)`. Makes runs resumable.
- `ops.air_event`: `id bigserial`, `thread_id`, `kind`, `payload jsonb`, `created_at`.
- `ops.ai_reservation`: `id`, `feature`, `est_usd`, `created_at`, `released_at`.
- `ALTER ops.ai_usage`: replace the feature CHECK with a superset that adds `air_chat`, `air_summary`, `air_research`, `air_web`; add nullable `thread_id` and `run_id`.
- `ops.setting` rows: `ai.monthly_cap_usd = 100`, `air.chat_model = claude-sonnet-5-5`, `air.research_model = claude-opus-5-5`, `air.max_listings_per_run = 60`, `air.max_photos_per_listing = 40`.

**Backend (create `scout/scout/air/`)**

- `spend.py`: the hard cap.
  - `cap_state(conn)` sums `ops.ai_usage.cost_usd` for all features since the cycle start (`budget.read_cycle`) plus open reservations.
  - `reserve(conn, feature, est_usd)` runs under an advisory lock and raises `CapReached` when spent + reserved + estimate exceeds the cap.
  - `settle(conn, reservation_id, attempts, ...)` calls `budget.record_usage`.
  - The estimate is the prompt estimate plus the full `max_tokens` output (`budget.estimate_attempt`).
  - Web-search requests are recorded as `air_web` rows from `usage.server_tool_use`.
- `provider.py`: request builder lifted from `ai/claude_chat.py`. Frozen tools and system text with one cache breakpoint; `<message>` wrappers with `escape_text`; refusal fallback `fallbacks: "default"` with beta `server-side-fallback-2026-07-01`; read `stop_reason` before content.
- `tools.py`: the registry of 3.7, with `strict_schema` and `decode_args` lifted from `ai/tool_adapter.py`; each call writes an `ops.mcp_call` row.
- `scope.py`: resolves `scope` to listing ids or a polygon.
- `turn.py`: the loop lifted from `jobs/chat_turn.py`. Thread advisory lock, 6 rounds or fewer, delta events, usage rows, summary of old turns.
- `research.py`, `events.py` (insert plus `NOTIFY`, lifted from `core/chat/events.py`), `jobs.py`, `prompts/{air_system,researcher_system,photo_review}.md`.
- `scout/scout/api/air.py`: contract 3.5; SSE lifted from `api/events.py`.
- Edit `ai/budget.py` only to add the four features to `FEATURES`.

S3 must copy what it needs from the files S1 deletes; it must not import them.

**Models**

- AiR chat: `claude-sonnet-5-5`, `output_config.effort` `low`, raised to `medium` when the turn calls `start_research`; `max_tokens` 4000.
- Researchers: `claude-opus-5-5` with `effort: "high"` set explicitly (the Opus 5.5 default is `medium`).
- No `thinking: disabled` and no forced `tool_choice`; both return 400 on these models.

**Researcher run (`scout:air.research`), code-driven fan-out**

1. Resolve listings, capped at `air.max_listings_per_run`. Photo URLs come from `photos.agent_proxy_url`. Verify the worker has the img-proxy key; `jobs/photo_keep.py` suggests it does.
2. A listing outside `listings.detail_filter` gets the result "no photos available".
3. Estimate: `count_tokens` on the first listing, extrapolated to the run. `start_research` returns `estimate_usd` and refuses when it exceeds the remaining budget.
4. `photo_review`: per listing, one Opus request with up to 20 images per request as URL image sources. Structured output `{has_feature, kind:'direct_exterior'|'through_window'|'through_door'|'generic_or_stock'|'none', confidence, photo_indexes, note}`, stored in `air_run_item`. Reserve before and settle after each request. On `CapReached`, set the run state to `cap_reached` and keep the partial results.
5. One Opus synthesis request writes the File markdown (ranked table with listing chips, evidence photo indexes, caveats). Then `files.create_file(actor="air", source_run_id=...)`, an `event` message in the thread with `refs` to the File, an SSE `file` event, and `notify.send(kind="air.run_done", link="/?file=<id>")`.
6. `listing_eval` and `area_research` use an Opus tool loop of 12 rounds or fewer with the read tools plus web tools, ending in `create_file`.
7. Respect the Worker's 2,500 agent URLs/day: 1,500 photos or fewer per run.

**Cap behaviour:** at the cap, `POST .../messages` returns 402. The reply message gets state `cap_reached` and body "AiR reached the monthly limit of $100. It works again on <resets_on>." The dock shows a spend line from `Spend`.

**Web (`lib/air/**`)**

- `AirDock.svelte`: desktop left dock (about 380 px, collapsible to a 56 px rail); phone bottom input bar that expands to a sheet. It sets the layout dock-width CSS variable.
- `AirThread.svelte`: message list, streamed reply using the `stream.ts` logic copied into `lib/air/stream.ts`, `RefChip`s, run cards with progress and Cancel, composer.
  - Listing chip → `mapCommands.selectListing`. File chip → `filesStore.open`.
  - A scope chip above the composer shows "In view", the saved area name, or "All areas" from `mapScope`; tapping it overrides `mode`.
- `air.ts`: API and SSE with poll fallback.

**Tests**

- Python:
  - `tests/air/test_spend_unit.py` and `tests/app/test_air_spend_db.py`, written first (money guard): the cap blocks at 100; reservations count; concurrent reserves under the lock; settle replaces the reservation; an unknown model is priced at Opus; cycle rollover.
  - `tests/air/test_tools_unit.py`: strict schemas within API limits, scope resolution, `sql_query` read-only.
  - `tests/app/test_air_api_db.py`: thread lazy create, message idempotency by `client_id`, per-user main thread privacy, shared file thread, 402 at cap.
  - `tests/jobs/test_air_turn_db.py`: fake `ClaudeCall`; tool loop, deltas, usage rows, refusal, `cap_reached`.
  - `tests/jobs/test_air_research_db.py`: fan-out, resume from `air_run_item`, stop at cap, File created, notify called, non-filter listing skipped.
  - `tests/db/test_air_migration.py`.
- Web: `unit/air/stream.test.ts`; `e2e/air.spec.ts` (send a message and assert the request body carries `scope` with `bounds` and `visible_listing_ids`; a mocked SSE reply renders; the run card progresses; the file event opens the File; 402 shows the cap text; the File thread uses `file_id`).

**Done when** `python`, `app-db`, `worker`, `migrations`, `web`, `web-unit` and `web-e2e` are green; E-2 passes; and a manual live check (`python -m scout.air.jobs live-check`: two tiny Sonnet requests, prints cost rows) is documented in `ops/runbooks/air.md` for the coordinator.

## 5. Risks

- **Budget:** a 60-listing photo review can cost several dollars on Opus. The estimate, reserve/settle and per-run caps are mandatory, not optional.
- **Scope of S1:** it is the largest diff. The edits to `mcp/tools/base.py`, `records.py` and `rows.py` change `/mcp` output shape (no `plan_notes`), so update `mcp/instructions.py` and the prompt-set tests with it.
- **Hidden plan references:** S2 should grep `scout/mobile/src/push.ts` and `MailPush.java` for mail push. The `mobile` CI job is independent and can be a follow-up.
- **`ops.outbox` channel `mail`** is reused by S4. S1's purge deletes old rows only; it must not drop the channel value.

### Critical Files for Implementation
- `scout/scout/api/app.py`
- `scout/scout/jobs/chat_turn.py`
- `scout/scout/ai/budget.py`
- `scout/web/src/routes/+page.svelte`
- `scout/web/src/lib/map/layers/listings.ts`

## PR-0 notes (as built)

- `lib/text/` also holds copies of `RefChip.svelte`, `links.ts` and a `types.ts` with the `Ref` type, because `RichText.svelte` and `richtext.ts` import them. `lib/text` has no import from `lib/chat`, so S2 can delete `lib/chat`.
- `lib/files/files.svelte.ts` also exports `filesStore.version`, a counter that `refresh()` raises.
- `lib/scope/scope.svelte.ts` exports `MapCommand`, `emptyScope()` and `MAX_VISIBLE_IDS = 500`. `set()` cuts `visible_listing_ids` to that count.
- Extension ticks run in each maintenance step after the scheduler steps, only when the scheduler is on and not in the initial step.
