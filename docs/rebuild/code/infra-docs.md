# Infrastructure, CI and project documents: code analysis

- Date: 2026-11-14
- Part: infrastructure, CI and project documents
- Scope: analysis only. This work changed no source code.
- Method: I read each file in the list fully. I also read the code that these files configure.
- Read from GitHub (read only, `gh` tool): the CI run list, the open pull request list and the repository visibility.
- Not read: `CREDENTIALS.local.txt` and `.env` files. Production values of environment variables are unknown.
- Not tested: I did not start containers. I did not use SSH. I did not send requests to the home server.
- Secret values: this report prints none. It gives the file and the line only.

## 1. Summary

1. The compose file defines seven containers. Four have a necessary function: `postgres`, `backend`, `scraper` and `cloudflared`. Three do not: `caddy`, `n8n` and `ntfy`.
2. **ntfy** is a small push-message server. No client subscribes to it. The Android app replaced it with a WebSocket. Verdict: drop.
3. **caddy** is a web server that adds HTTPS. Here it serves only port 8443 for private access (Tailscale or home network). The public address does not use it. Verdict: drop.
4. **n8n** is a visual workflow tool. The Python scheduler replaced it in June 2026. The default mode does not use it. Verdict: drop.
5. The target is three app containers (app, database, worker) plus one tunnel connector (`cloudflared`). The honest count is four processes. See section 6.
6. Security: a credential for the live scraper browser is in the repository as a default value. Login is off by default. Three ports are open to each device on the home network.
7. CI is red. Each CI run that I read from 2026-09-10 to 2026-10-28 failed. CI runs no tests. Twelve Dependabot pull requests are open.
8. Each of the four project documents is stale. The repository cannot recreate the live database. The Cloudflare configuration is not in the repository.
9. The infrastructure itself sends little traffic from the home IP address. The compose file has no proxy setting and no switch that stops the scheduler. A plain `docker compose up -d` starts the scrape traffic again.

## 2. Files

| File | Lines | Last change | Purpose |
|---|---|---|---|
| `scout/docker-compose.yml` | 179 | 2026-10-28 | Defines the seven containers. |
| `scout/caddy/Caddyfile` | 78 | 2026-09-07 | Six HTTPS host names on port 8443. |
| `scout/caddy/Dockerfile` | 8 | 2026-06-18 | Builds Caddy with the Cloudflare DNS plugin. |
| `scout/.env.example` | 4 | 2026-06-18 | Example environment file. Three variables. |
| `.github/workflows/ci.yml` | 61 | 2026-06-18 | CI: three jobs. |
| `.github/dependabot.yml` | 21 | 2026-06-18 | Weekly dependency pull requests. |
| `scout/tools/e2e.py` | 65 | 2026-06-18 | Browser check that makes screenshots of each tab. |
| `scout/tools/smoke.sh` | 37 | 2026-06-18 | API check with row-count floors. |
| `README.md` | 139 | 2026-06-18 | Project overview. |
| `scout/README.md` | 81 | 2026-06-18 | Description of the June prototype. |
| `scout/PROGRESS.md` | 387 | 2026-06-22 | Log of an autonomous build session (2026-06-17 to 2026-06-19). |
| `scout-claude-code-build-prompt.md` | 322 | 2026-06-18 | The original specification. |

Related code that I read for context: `backend/Dockerfile`, `scraper/Dockerfile`, `scraper/entrypoint.sh`, both `requirements.txt` files, `backend/app/main.py`, `config.py`, `notifications.py`, `services/ntfy.py`, `services/n8n.py`, `routers/n8n.py`, `routers/captcha_proxy.py`, `routers/activity.py`, `scraper/app/relay.py`, `scraper/app/config.py`, `n8n/flows/README.md`, and parts of `scheduler.py`, `mcp_server.py`, `services/mail.py`, `routers/auth.py`, `MainActivity.kt` and `PushService.kt`. I also read the sibling reports in `docs/rebuild/code/` for agreement.

## 3. Containers

### 3.1 Overview

| Container | Image or build | Host ports | Volumes | Purpose |
|---|---|---|---|---|
| `postgres` | `postgis/postgis:16-3.4` | none | `./db/schema.sql` (read only, first start only). `/mnt/cache/appdata/scout/pgdata` | The one database. Scout tables and n8n tables share it. |
| `backend` | build `./backend` (Python 3.12, FastAPI) | `127.0.0.1:8000` | `./backend/app/web` (the UI files, live from disk) | REST API, web UI at `/ui`, MCP server at `/mcp`, job scheduler, mail, public CAPTCHA proxy. |
| `scraper` | build `./scraper` (Playwright image, Patchright, Xvfb, x11vnc, noVNC) | `127.0.0.1:9100` | none | Stealth browser. Control API on 9100. noVNC screen on 6080 (internal only). |
| `caddy` | build `./caddy` (Caddy + Cloudflare DNS plugin) | `8443` on all interfaces | `./caddy/Caddyfile`, named volumes `caddydata` and `caddyconfig` | HTTPS for private access. |
| `cloudflared` | `cloudflare/cloudflared:latest` | none | none | Outbound tunnel to Cloudflare. It gives the public address `app.scoutguide.net`. |
| `n8n` | `n8nio/n8n:latest` | `5678` on all interfaces | `/mnt/cache/appdata/scout/n8ndata` | Workflow tool. It stores its data in the Scout database. |
| `ntfy` | `binwiederhier/ntfy:latest` | `8080` on all interfaces | `/mnt/cache/appdata/scout/ntfydata` | Push-message server. |

All seven containers share one default Docker network. Each container can reach each other container.

### 3.2 postgres (`docker-compose.yml:4-24`)

- The image tag names one version: PostGIS 16-3.4. This agrees with the live profile (postgis 3.4.3).
- The data directory is a bind mount on the Unraid cache drive (line 18). The comment at lines 14-17 gives the reason: a named volume lives inside `docker.img` and is at risk.
- The first start runs only `schema.sql` (line 13). The files in `db/migrations/` do not run automatically.
- The password default is `scout` (line 10). The container publishes no host port. Only containers on the compose network can connect.
- A health check exists (lines 19-23). `backend` and `n8n` wait for it.
- n8n uses the same database and the same database user (lines 140-144). The live profile shows about 110 n8n tables in the `public` schema.
- Quality: good. Verdict: keep. Give it a real password, a migration runner and a backup job.

### 3.3 backend (`docker-compose.yml:26-79`, `scout/backend/Dockerfile`)

- One process does five jobs: API, UI files, MCP, scheduler and public CAPTCHA proxy.
- The host port is on the loopback address only (line 74). Public traffic arrives through `cloudflared` on the compose network.
- The UI folder is a bind mount (line 78). A UI change needs no image build. The result: the files on the server are the release, not the image.
- The environment block holds 23 variables. Lines 36-45 configure RapidAPI with 7 of them. `PROGRESS.md:27-30` says that path is dead.
- `SCOUT_AUTH_REQUIRED` defaults to `false` (line 47).
- `SCOUT_SECRET_KEY` defaults to empty (line 58). The comment at lines 56-57 says that an empty value makes a new key at each rebuild and orphans each stored API key.
- Lines 64-67 configure DKIM for a direct mail send from the home server.
- No health check. No memory limit.
- Quality: fair. Verdict: refactor into the target "app" container. Move the scheduler to the worker.

### 3.4 scraper (`docker-compose.yml:81-99`, `scout/scraper/Dockerfile`, `entrypoint.sh`)

- The image is the Playwright base image at v1.49.0 plus Xvfb, x11vnc, noVNC and Patchright Chromium.
- `entrypoint.sh:16` starts x11vnc with `-nopw`. The VNC screen has no password.
- Port 6080 (noVNC) has no host port. It is reachable through the backend proxy and through Caddy.
- Memory limit 3 GB and shared memory 1 GB (lines 97-98). The comment says the limit protects Plex.
- The compose file gives the scraper no proxy variable. The scraper code has no proxy option. Each scrape request leaves from the home IP address.
- Quality: fair. Verdict: rewrite as the target "worker" container. See `scraper.md` and `scheduler.md`.

### 3.5 caddy (`docker-compose.yml:101-115`, `Caddyfile`, `caddy/Dockerfile`)

See section 5.2.

### 3.6 cloudflared (`docker-compose.yml:117-126`)

- The container runs `tunnel --no-autoupdate run` with a token. The tunnel rules are in the Cloudflare dashboard, not in the repository.
- `captcha_proxy.py:3-6` states that the tunnel sends traffic to `backend:8000` directly.
- The image tag is `latest`.
- Quality: fair. Verdict: keep. Fix the image version. Record the tunnel rules in the repository.

### 3.7 n8n (`docker-compose.yml:128-155`)

See section 5.3.

### 3.8 ntfy (`docker-compose.yml:157-168`)

See section 5.1.

## 4. Network paths

| Path | Route | Evidence |
|---|---|---|
| Public | Phone or browser, then Cloudflare (HTTPS), then `cloudflared`, then `backend:8000` | `captcha_proxy.py:3-6`, `docker-compose.yml:49-51`, `version.json` (`base_url` has no port) |
| Private HTTPS | Device on Tailscale or the home network, then host port 8443, then `caddy`, then `backend`, `scraper` or `n8n` | `Caddyfile`, `docker-compose.yml:108` |
| Direct, no TLS | Device on the home network or tailnet, then host port 5678 (`n8n`) or 8080 (`ntfy`) | `docker-compose.yml:149`, `:165` |
| On the server only | `127.0.0.1:8000` (`backend`) and `127.0.0.1:9100` (`scraper`) | `docker-compose.yml:74`, `:95` |

The original design was private access only (`scout-claude-code-build-prompt.md:51-52`). The public tunnel came later. The compose comments still describe the old design in three places (lines 72-73, 96 and 108).

## 5. ntfy, caddy, n8n and cloudflared in plain words

### 5.1 ntfy

**What it is.** ntfy is a small server that sends push messages to a phone. A program sends a short text to a "topic". A phone app that subscribes to the topic shows the text as a notification. It needs no Google push service.

**Why it is here.** The June specification wanted push with no Google service (`scout-claude-code-build-prompt.md:52`). The first Android prototype used the ntfy phone app.

**What it does now.**

- The backend sends a second copy of each alert to topic `scout-alerts` (`notifications.py:68-70`).
- The route planner sends "next stop" to topic `scout-advance` (`routers/activity.py:86-96`).
- The scraper sends a second copy of the CAPTCHA alert to topic `scout-captcha` (`scraper/app/relay.py:48-56`).
- The MCP tool `send_notification` sends only to ntfy (`mcp_server.py:125-130`).

**Who receives the messages.** I found no subscriber.

- The Android app has its own push service on a WebSocket. Its comment says that it replaces the ntfy app (`PushService.kt:32`, `MainActivity.kt:203`).
- The code calls ntfy an "optional secondary" (`notifications.py:7`) and writes "if you ever subscribe" (`relay.py:48`).
- The web UI has no ntfy code.
- Two message titles contain a dash that is not ASCII. `meta-routing.md` (defect C7) says these sends probably fail each time. I did not test this.

**Features that stop if the owner removes ntfy.**

1. The second copy of each alert. The first copy (database table, WebSocket, Android notification) continues.
2. The MCP tool `send_notification`. Today its message probably reaches no person.
3. The "next stop" push of the route planner. The owner removes the route planner.
4. The option to use the third-party ntfy phone app on port 8080.

No feature that the couple uses stops. Each alert needs one HTTP call less.

**Verdict: drop.** It has no necessary function. Remove `services/ntfy.py`, the three topic settings in `config.py:14-17`, the topic name in `/health` (`main.py:116`) and the data folder.

**Note for the iPhone app.** A push notification on an iPhone needs the Apple push service (general knowledge, not from this code). ntfy does not remove that need for a custom app. This supports the verdict.

### 5.2 caddy

**What it is.** Caddy is a web server that stands in front of an app. It receives HTTPS requests, holds the certificate, and passes each request to the correct container.

**Why it is here.** The June design had no public address. Phones reached the server through Tailscale. Caddy gave those private addresses a valid HTTPS certificate. It gets the certificate from Let's Encrypt with a Cloudflare DNS check (`Caddyfile:1-4`, `caddy/Dockerfile:1`).

**What it does now.** It listens on host port 8443 and serves six host names.

| Host name (port 8443) | Sends to | Lines | Note |
|---|---|---|---|
| `app.scoutguide.net` | `backend:8000`. One path goes to `scraper:6080` | 8-22 | The path contains the CAPTCHA token (line 16). |
| `captcha.scoutguide.net` | `scraper:6080` | 25-30 | No token. No login. |
| `mcp.scoutguide.net` | `backend:8000` | 33-39 | Private only. A cloud AI service cannot reach it. |
| `n8n.scoutguide.net` | `n8n:5678`. Path `/scout-sso` goes to the backend | 44-60 | Removes the frame protection header for the embedded editor. |
| `scout.iamjason.net` | `backend:8000` | 65-71 | Old name. For the old Android app. |
| `captcha.iamjason.net` | `scraper:6080` | 73-78 | Old name. No token. No login. |

**What does not use it.** The public address `app.scoutguide.net` (port 443) goes through Cloudflare Tunnel to the backend. Caddy is not in that path (`captcha_proxy.py:3-6`). Cloudflare supplies HTTPS there.

**Features that stop if the owner removes caddy.**

1. HTTPS on port 8443 for the six host names.
2. The installed Android app, if it uses its default address. `android.md:322` says that APK 1.5 has the default `https://scout.iamjason.net:8443`. The address is a setting in the app. The rebuild replaces this app.
3. The n8n editor inside the Automations tab and the n8n single sign-on (`Caddyfile:48-56`). These stop with n8n.
4. The private CAPTCHA screen. The public CAPTCHA proxy in the backend continues.
5. The private MCP address. The public MCP path `app.scoutguide.net/mcp` continues.
6. Automatic certificates for the private names.

The public web app, the public MCP path, mail and scraping do not stop.

**Verdict: drop.** Cloudflare gives HTTPS for the public address. The target has no private-only host. One less container, one less build, one less use of the Cloudflare API token.

**Condition.** If the owner wants a private admin path later, Tailscale can give it without Caddy.

### 5.3 n8n

**What it is.** n8n is a visual tool for automation. A person draws a workflow from boxes: a timer, an HTTP call, a database step.

**Why it is here.** The June specification gave n8n the schedule and the "after the database" work (`scout-claude-code-build-prompt.md:36`, `:126-129`).

**What it does now.**

- The Python scheduler replaced it for schedules. `n8n/flows/README.md:3-8` says "Superseded".
- `SCOUT_ORCHESTRATOR` defaults to `python` (`docker-compose.yml:55`, `config.py:43`). In this mode n8n has no role in scraping.
- The repository holds no workflow file. `n8n/flows/` has only a README. Any workflow exists only in the database.
- The container stores its tables in the Scout database (about 110 tables).

**Features that stop if the owner removes n8n.**

1. The Automations tab: embedded editor, workflow list, activate switch (`index.html:445-455`, `app.js:2294-2317`).
2. The backend routes `/n8n/status`, `/n8n/sso`, `/n8n/workflows` and `/n8n/workflows/{id}/activate` (`routers/n8n.py`).
3. Seven MCP tools: list, get, create, update, activate and delete a workflow, and trigger a webhook (`mcp_server.py:225-271`).
4. Custom pages that read from an n8n webhook (`routers/pages.py:54-76`). The `pages` table is empty. No live page stops.
5. The timed run of registry scrapers. The comment at `routers/scrapers.py:1` says that an n8n workflow calls `/scrapers/run-due`. I found no call from the Python scheduler. The `scrapers` table is empty. No live scraper stops.
6. Recurring scrape jobs, but only if production uses `SCOUT_ORCHESTRATOR=n8n` (`scheduler.py:712-720`). The production value is unknown. The default is `python`.
7. Each workflow that the owner made in the editor. The count is unknown.
8. Small items: the token scope `n8n` (`routers/tokens.py:15`, `permissions.py:65`), the permission group `automations` (`permissions.py:50-51`), the parent-domain login cookie (`routers/auth.py:42-46`), the Caddy host, and three stored secrets (`n8n_api`, `n8n_owner_email`, `n8n_owner_pw`).

In `python` mode these continue: the scrape queue, recurring jobs, the news scan and the research watch (`scheduler.py:709-716`).

**Verdict: drop.** This agrees with the owner decision. The removal also drops about 110 tables, one open port and one `latest` image.

### 5.4 cloudflared

**What it is.** A small program that opens an outbound connection from the home server to Cloudflare. Cloudflare then sends visitors of `app.scoutguide.net` through that connection.

**Why it matters.** The home router needs no open inbound port. Visitors see a Cloudflare address, not the home IP address. The traffic goes only to Cloudflare, so it does not cause a bad reputation for the home IP address.

**Verdict: keep.** The public MCP server and both phone apps need a public HTTPS address.

## 6. Which containers to remove or merge

| Current container | Action | Target | Reason |
|---|---|---|---|
| `postgres` | Keep | database | The center of the target design. |
| `backend` | Refactor | app | API, UI, MCP, login. Move the scheduler to the worker. |
| `scraper` | Rewrite | worker | Job loop and data source adapters. Chromium only if a source needs it. |
| `cloudflared` | Keep | tunnel connector | Public HTTPS with no open port. |
| `caddy` | Remove | none | Cloudflare gives HTTPS. |
| `n8n` | Remove | plain code in the worker | Owner decision. |
| `ntfy` | Remove | in-app notifications in the app | No subscriber. |

Facts for the plan:

- The owner prefers three containers. The public address needs the tunnel connector. The count is three app containers plus one connector.
- The connector has no app logic and no data. Estimate: under 100 MB RAM.
- An alternative is to run `cloudflared` inside the app container. I do not recommend it. Two processes in one container make restarts and logs harder.
- If a paid listing source replaces the stealth browser, the worker needs no Chromium, no Xvfb, no noVNC and no CAPTCHA relay. Then the CAPTCHA proxy and its token disappear fully.
- Functions to merge: the scheduler (from `backend`) and the scrape code (from `scraper`) go into one worker. The notification function of ntfy goes into the app. The schedule function of n8n goes into the worker.

## 7. CI and test tools

### 7.1 CI workflow (`.github/workflows/ci.yml`)

The workflow runs at each push and each pull request. It has three jobs on GitHub servers.

| Job | Lines | Steps | Blocks? |
|---|---|---|---|
| `static-checks` | 14-31 | Python syntax (`compileall`), `node --check` for `app.js`, JSON check for `version.json`, `docker compose config -q` | Yes |
| `secret-scan` | 34-42 | gitleaks on the full git history | Yes |
| `python-security` | 47-61 | bandit (medium and higher), pip-audit for both requirements files | Yes |

Facts from GitHub (read on 2026-11-14):

- The latest run (2026-10-28, commit `06f8ae4`) failed. The bandit step found 9 medium findings (rule B608). One location is `services/research.py:236`.
- Each CI run in the list from 2026-09-10 to 2026-10-28 failed (6 runs).
- The last successful CI run was on 2026-06-25.
- The gitleaks job passed on 2026-10-28. It did not detect the CAPTCHA token in the compose file.
- The repository is private.

Gaps:

- CI runs no tests. `scout/backend/tests/test_optimization.py` exists, and `pytest` is in `requirements.txt:16`.
- CI builds no image. It does not check the SQL migrations. It does not build the Android app.
- The JavaScript check covers `app.js` only. It does not cover `mail-worker/worker.js`.
- The compose check proves syntax only. Each variable has a default, so the check passes with no `.env`.
- The header comment says the security job is "report-only" (line 7). The job comment says "BLOCKING" (lines 44-46).
- Line 8 names a "Tier 2 boot-smoke" section in the README. The README has no such section.

Quality: fair. Verdict: refactor. The job list is a good base. The red state removes its value.

### 7.2 Dependabot (`.github/dependabot.yml`)

- Weekly pull requests for pip (backend, scraper) and for GitHub Actions.
- It does not cover Docker images or Gradle.
- Twelve pull requests are open. The oldest is from 2026-06-18.
- `backend/requirements.txt:1-7` says to change versions "deliberately, one at a time". The two rules conflict. The result is a backlog.

Quality: fair. Verdict: refactor. Add the Docker ecosystem. Group minor updates. Merge or close the backlog.

### 7.3 Browser check (`scout/tools/e2e.py`)

- The script runs inside the scraper container, because Patchright is there (lines 1-2, 8-11).
- It loads the UI at an internal address, clicks each tab, and saves full-page screenshots (lines 32-45).
- It collects console errors, page errors and failed requests (lines 28-30).
- An optional step opens one listing (lines 46-61).
- It prints a JSON result (lines 64-65).

Limits:

- It always exits with code 0. It cannot fail a build.
- It has no login step. With login on, each tab click probably fails after 6 seconds.
- The default tab list has 7 tabs (line 16). `PROGRESS.md:369` says the app had 12 tabs in June.
- The script has a fixed host name, `scout-backend-1` (line 13).
- A person must copy the file into the container first (`PROGRESS.md:10-12`).

Quality: fair. Verdict: rewrite. Keep the idea.

### 7.4 API check (`scout/tools/smoke.sh`)

- The script runs on the Unraid host against `127.0.0.1:8000` (lines 2-4).
- It requires HTTP 200 from 9 routes (lines 14-22). It reports 4 more routes with no failure (lines 24-27).
- It compares three row counts with floors: listings 5,000, campgrounds 3,500, events 150 (lines 29-35).

Limits:

- It sends no login data. With login on, each check returns 401.
- The map box is Boise (line 16). The script has a fixed container name (lines 17 and 30).
- The floors are from June. The live counts are 13,132, 3,652 and 2,586.
- CI does not run it.

Quality: fair. Verdict: rewrite. Keep the idea of count floors. It is a good check after the data move.

## 8. Project documents

### 8.1 State of each document

| Document | State | Quality | Verdict |
|---|---|---|---|
| `README.md` | Clear text. Stale since June. It says "No third-party hosting" (lines 8-10). It lists no tunnel, no MCP, no mail. It says login has no page (lines 111-113). A login form now exists (`index.html:467-482`). | Fair | Rewrite |
| `scout/README.md` | Describes the first prototype. It names files that moved. It lists the scraper as "later". | Poor | Drop |
| `scout/PROGRESS.md` | A session log. It ends with a stale "Next action" (line 387). It holds a personal email address (line 374). It records lost migration files (line 365). | Poor as a current document | Drop. Archive it. |
| `scout-claude-code-build-prompt.md` | A careful specification. It is honest about limits. The owner decisions of 2026-11-14 replace large parts. It calls itself "the source of truth" (line 6). | Good as history | Drop as a source of truth. Archive it. |

### 8.2 Goals that the owner stated before

Source codes: BP = `scout-claude-code-build-prompt.md`. RM = `README.md`. PR = `scout/PROGRESS.md`.

| # | Goal | Source | State after the decisions of 2026-11-14 |
|---|---|---|---|
| 1 | A personal system for one user, not a product | BP:29 | Same. Two users now. |
| 2 | Scrape real-estate listings two times each day, with photos | BP:31-32 | Changed. A paid source is acceptable. The home IP address must stay clean. |
| 3 | Keep an append-only history of price and status | BP:32, BP:130-131 | Same. The live table has 626,060 snapshot rows. |
| 4 | Monitor campground availability and notify when a site opens | BP:33-34 | Not decided. The owner keeps campgrounds as a map layer. He did not name availability alerts. |
| 5 | Web UI: activity dashboard, data browse, CAPTCHA screen | BP:35 | Changed. Map first. A raw data explorer. The CAPTCHA screen depends on the listing source. |
| 6 | n8n for schedules and workflows | BP:36, BP:126-129 | Dropped. |
| 7 | Send CAPTCHA challenges to the phone | BP:37, BP:220-222 | Depends on the listing source. No stealth browser means no CAPTCHA relay. |
| 8 | Native mobile app, Android first, iOS later | BP:38-40, BP:132-134 | Changed. The iPhone app is now necessary. |
| 9 | Main feature: a route past the most matching houses, on Android Auto, with a leg relay | BP:38-40, BP:144-181 | Dropped. The owner removes the route planner. |
| 10 | Show nearby listings on the car screen | BP:187-189 | Kept in a new form: "drive with me" (Window Shop) in Android Auto. |
| 11 | Events, and campgrounds near events | BP:41, BP:233-234 | Events stay as a map layer. The suggestion feature is not decided. |
| 12 | Private access through Tailscale only | BP:47-52 | Changed. The MCP server and the app are public with login. |
| 13 | Push with ntfy, no Google push service | BP:52, BP:124 | Dropped with ntfy. The push design for two phone types is open. |
| 14 | Secrets in `.env`, never in the repository | BP:23 | Same. One default value breaks this rule today (section 12). |
| 15 | Work method: propose first, build in phases, run and verify, state limits | BP:13-22 | Still useful. |
| 16 | The agent must not enter credentials or make payments | BP:286-287 | Still useful. |
| 17 | CarPlay only as a possible extra | BP:239-241, BP:269-270 | Not decided. |
| 18 | One map with listings, campgrounds and events | RM:3-6, RM:19-20 | Same, plus restaurants, coffee, wineries, breweries, shopping and entertainment. |
| 19 | Decision pages: Invest, Neighborhoods, Explore | RM:25-30, PR:90-148 | Not in the new scope list. Not decided. |
| 20 | Self-hosted, no third-party hosting | RM:8-10 | Changed. Cloudflare, a mail service and a paid data source are acceptable. |
| 21 | "keep scrape volumes gentle" | RM:12-13 | Same intent. The old system did not achieve it. |
| 22 | Paid sources are optional, with keys in an encrypted store | RM:9-10, RM:39-41, PR:31-40 | Same idea. |
| 23 | UI updates with no app rebuild | RM:57-59 | Still useful for both phone apps. |
| 24 | Add cities with a radius. The list controls recurring scrapes | RM:31-32, PR:22-29 | Changed. Fixed areas: the Utah corridor and Boise. Other Idaho collection stops. |
| 25 | Login with email, password and TOTP | RM:109-113, PR:83-89 | Now necessary, not optional. |
| 26 | AI weekend planner and hotspots | PR:53-60 | Changed. AI access now goes through MCP from the phone apps. |
| 27 | Weather, flood zone, parks, schools, walk score near a listing | PR:41-44, PR:61-67 | Not in the new scope list. Not decided. |
| 28 | Design quality: WCAG contrast, tap target size, one fix in each pass | PR:193-197 | Still useful. |
| 29 | Group the navigation, because 12 tabs scroll | PR:369 | Agrees with "a less complicated system". |

### 8.3 What the old specification says about Android Auto

The owner now asks for a third-party method that runs any app in Android Auto. The June specification already has a position:

- BP:187-189 says that an official template (`PlaceListMapTemplate`, category POI) can show nearby listings as a map with a numbered list. It says that a sideload through Android Auto developer mode is possible.
- BP:190-192 says that an app cannot mirror its own UI to the car screen officially. It names Screen2Auto and AAAD. It rates them "fragile/flagged/parked-only — not a foundation".
- BP:195 says that WebViews are for the phone only, not the car screen.

These are statements of the document. I did not verify them in this part. The Android research must test both paths.

### 8.4 Facts from this part for the cost question

The owner asks if map tiles and email cost money. This part can give only what the current code uses:

- Map tiles: the web UI loads tiles from the public OpenStreetMap tile server (`app.js:946`). The repository holds no key and no paid plan for tiles.
- Inbound mail: Cloudflare Email Routing sends mail to a Worker. This is not a mailbox that a phone mail app can open.
- Outbound mail: Resend, or a direct send from the home server (`services/mail.py:341-343`).
- The repository holds no paid plan for mail.

Prices and the choice of a mailbox service are the task of the research reports.

## 9. Components: quality and verdict

| # | Component | Files | Quality | Verdict | Reason |
|---|---|---|---|---|---|
| 1 | Database container | `docker-compose.yml:4-24` | Good | Keep | Fixed image, health check, correct data path. Remove the n8n tables. |
| 2 | Backend container definition | `docker-compose.yml:26-79` | Fair | Refactor | Too many jobs in one process. Dead variables. Login off by default. |
| 3 | Scraper container definition | `docker-compose.yml:81-99` | Fair | Rewrite | No proxy option. Token in a default. Becomes the worker. |
| 4 | Caddy | `docker-compose.yml:101-115`, `caddy/*` | Fair | Drop | Private access only. Cloudflare gives HTTPS. |
| 5 | Cloudflare Tunnel connector | `docker-compose.yml:117-126` | Fair | Keep | Necessary for the public address. Fix the version. |
| 6 | n8n | `docker-compose.yml:128-155`, `n8n/flows/README.md` | Poor | Drop | Owner decision. Shares the database. Open port. |
| 7 | ntfy | `docker-compose.yml:157-168` | Poor | Drop | No subscriber. No access control. |
| 8 | Example environment file | `.env.example` | Poor | Rewrite | 3 of 28 variables. |
| 9 | CI workflow | `.github/workflows/ci.yml` | Fair | Refactor | Good job list. Red. No tests. |
| 10 | Dependabot | `.github/dependabot.yml` | Fair | Refactor | No Docker cover. A backlog of 12. |
| 11 | Browser check | `tools/e2e.py` | Fair | Rewrite | Cannot fail. No login. |
| 12 | API check | `tools/smoke.sh` | Fair | Rewrite | No login. Fixed values. |
| 13 | Root README | `README.md` | Fair | Rewrite | Stale. |
| 14 | Prototype README | `scout/README.md` | Poor | Drop | Describes a system that no longer exists. |
| 15 | Progress log | `scout/PROGRESS.md` | Poor | Drop | A log, not a document. Personal data. |
| 16 | Build specification | `scout-claude-code-build-prompt.md` | Good | Drop | Replaced by the new decisions. Archive it. Keep ideas (section 14). |

## 10. Defects

| ID | Severity | File and line | Defect |
|---|---|---|---|
| I1 | High | `scout/docker-compose.yml:52`, `:93`. `scout/caddy/Caddyfile:16` | The CAPTCHA path token is in the repository as a default value. See section 12. |
| I2 | High | `scout/docker-compose.yml:47` | Login is off by default. The backend is public through the tunnel. If `.env` lacks the variable, the API is open. `.env.example` does not list it. |
| I3 | High | `README.md:85-92`, `scout/db/migrations/014_roles.sql:29`, `scout/docker-compose.yml:13` | The repository cannot build the database. No file creates `users` or `secrets`. Migration 014 alters `users` and fails on a new database. `PROGRESS.md:365` names the lost files. See `db-schema.md` D1. |
| I4 | Medium | `scout/caddy/Caddyfile:25-30`, `:73-78`. `scout/docker-compose.yml:108` | Two host names give the live scraper browser with no token and no login. Port 8443 is open on each host interface. |
| I5 | Medium | `scout/docker-compose.yml:149`, `:165`, `:137` | n8n (5678) and ntfy (8080) are open on each host interface. ntfy has no access configuration. n8n has the secure cookie flag off. |
| I6 | Medium | `scout/docker-compose.yml:140-144`, `:131` | n8n uses the Scout database and the Scout database user. It has full rights on Scout data. A new `latest` image can change its tables at start. |
| I7 | Medium | `scout/docker-compose.yml:120`, `:131`, `:160`. `scout/caddy/Dockerfile:4-7` | Five images and one plugin have no fixed version. `caddy/Dockerfile:2-3` records one build failure from this. `backend/requirements.txt:1-7` records one production failure from a loose version. |
| I8 | Medium | `scout/.env.example:1-4` | The file lists 3 of the 28 variables that the compose file reads. It omits `SCOUT_SECRET_KEY`, `SCOUT_AUTH_REQUIRED`, `TUNNEL_TOKEN`, the Cloudflare variables and the two scraper tokens. |
| I9 | Medium | `.github/workflows/ci.yml:57` | CI is red at the head commit. The bandit step fails with 9 medium findings. Each listed run since 2026-09-10 failed. |
| I10 | Medium | `.github/workflows/ci.yml:14-31` | CI runs no tests and builds no image. |
| I11 | Medium | `scout/docker-compose.yml:30-67` | The compose file passes no variable that disables the scheduler. `config.py:39` enables it by default. Each start of the stack starts scrape jobs. |
| I12 | Medium | `scout/docker-compose.yml:60`, `:106` | One Cloudflare token serves the backend (mail database) and Caddy (DNS records). The token needs both rights. See `mail.md` X4. |
| I13 | Medium | `scout/docker-compose.yml:64-67` | The compose file configures a direct mail send from the home server. `services/mail.py:341-343` uses it when no Resend key exists. Mail from a home IP address is a reputation risk (general knowledge). |
| I14 | Medium | `scout/scraper/app/relay.py:51-54` with `scout/docker-compose.yml:165` | The CAPTCHA alert to ntfy carries the noVNC address, which contains the token. ntfy is open on the home network. |
| I15 | Low | `scout/tools/smoke.sh:7`, `:14-22`, `:16`, `:29` | No login data. Fixed Boise box. Floors from June. |
| I16 | Low | `scout/tools/e2e.py:64-65`, `:16`, `:13` | The script cannot fail. Seven of 12 tabs. Fixed host name. No login step. |
| I17 | Low | `.github/workflows/ci.yml:7`, `:8`, `:44-46` | Two comments disagree. One comment names a README section that does not exist. |
| I18 | Low | `scout/docker-compose.yml:72-73`, `:96`, `:170-172` | Three stale comments. One says the scraper comes "in later phases". The scraper is 90 lines above. |
| I19 | Low | `scout/docker-compose.yml:174-177` | The file declares three named volumes and does not use them: `pgdata`, `n8ndata`, `ntfydata`. |
| I20 | Low | `scout/docker-compose.yml:36-45` | Seven RapidAPI variables configure a path that `PROGRESS.md:27-30` calls dead. |
| I21 | Low | `scout/docker-compose.yml:111-112` | Caddy keeps its certificates in named volumes. Lines 14-17 of the same file say that named volumes are at risk on Unraid. |
| I22 | Low | `.github/dependabot.yml:4-21` | No Docker cover and no Gradle cover. Twelve open pull requests. |
| I23 | Low | `.github/workflows/ci.yml:17`, `:18`, `:23`, `:40`, `:10-12` | Actions use major tags, not commit hashes. No `permissions` block. A pull request branch runs CI two times. |
| I24 | Low | `scout/docker-compose.yml:26-126` | `backend`, `scraper`, `caddy` and `cloudflared` have no health check. |
| I25 | Low | `scout/PROGRESS.md:374` | A personal email address is in a tracked file. `scraper/app/config.py:17` and `PushService.kt:59` hold a tailnet host name. |
| I26 | Low | `README.md:8-10`, `:47-55`, `:63`, `:104-113` | Stale statements about hosting, the container list, key storage and login. |
| I27 | Low | `scout/caddy/Caddyfile:62-78` | The old host names stay "until the new APK ships". The source default changed (`MainActivity.kt:62`). `android.md:321-322` says that the built APK 1.5 still has the old default. |

## 11. Dead code and stale text

| Location | Item |
|---|---|
| `scout/docker-compose.yml:174-177` | Unused named volumes. |
| `scout/docker-compose.yml:36-45` | RapidAPI variables. |
| `scout/docker-compose.yml:35`, `:88-89` | ntfy variables. No subscriber. |
| `scout/docker-compose.yml:170-172` | Comment about future phases. |
| `scout/caddy/Caddyfile:62-78` | Old host names. |
| `scout/caddy/Caddyfile:33-39` | Private MCP host. A cloud AI service cannot reach it. |
| `scout/n8n/flows/README.md` | The only file in the n8n folder. It says "Superseded". |
| `scout/README.md` | The full file. |
| `scout/PROGRESS.md:383-387` | "Open issues: none yet" and a "Next action" that the session completed in June. |
| `.github/workflows/ci.yml:8` | Reference to a missing README section. |
| `scout/tools/e2e.py:8-11` | Second import path for plain Playwright. The scraper image has Patchright. |

## 12. Security problems

1. **Committed capability token (I1, High).**
   - The token is the only credential for the live scraper browser. The VNC server has no password (`scraper/entrypoint.sh:16`).
   - `main.py:101` exempts the path from login.
   - The value is in three places in the repository. It entered with commit `c855a1d` on 2026-09-07. It is in the git history and on GitHub.
   - The repository is private. This limits the exposure.
   - The gitleaks job did not detect it.
   - The stack does not run now, so the path is not live.
   - Action: do not start the old stack with this value. The best fix is to remove the CAPTCHA surface. If it stays, put the token in `.env` only and change the value.
2. **Login default (I2, High).** The public tunnel sends each request to the backend. The compose default leaves the API open. The production value is unknown.
3. **Open ports on the home network (I4, I5, Medium).** Ports 8443, 5678 and 8080 listen on each interface. A device on the home network or the tailnet can reach the scraper browser, the n8n editor and each ntfy topic. If the router forwards one of these ports, the severity is High. I did not verify the router.
4. **Shared database and network (I6, Medium).** n8n can read and write each Scout table. Each container can call the scraper control API on port 9100.
5. **Token in alerts (I14, Medium).** The CAPTCHA address goes to ntfy and into the `notifications` table. See `meta-routing.md` S2.
6. **One Cloudflare token for two uses (I12, Medium).**
7. **Images with no fixed version (I7, Medium).** A pull installs code that no person reviewed.
8. **CI gives no protection now (I9, I10).** A build that stays red hides new findings.
9. **Secrets file gap (I8).** `SCOUT_SECRET_KEY` is not in the example file. If production never set it, the key is a file inside the backend container. See risk R6.

## 13. Outbound network requests

"Home IP" means: the request leaves from the home IP address.

| # | Source | Target | Purpose | Home IP | Volume |
|---|---|---|---|---|---|
| 1 | `docker-compose.yml:7`, `:120`, `:131`, `:160`. Three Dockerfiles | Docker Hub, Microsoft container registry | Image download | Yes | Only at a pull or a build. Estimate: under 20 pulls each month. |
| 2 | `caddy/Dockerfile:5` | Go module proxy, GitHub | Build Caddy with the plugin | Yes | Only at a build. |
| 3 | `backend/Dockerfile:4-7`, `scraper/Dockerfile:7-16` | Debian and Ubuntu package servers, PyPI, the Chromium download server | Build the images | Yes | Only at a build. |
| 4 | `docker-compose.yml:6`, `:103`, `:119`, `:130`, `:159` | `cdn.jsdelivr.net` | Icons for the Unraid Docker page | Yes | Estimate: 5 small files, cached. Not verified. |
| 5 | `Caddyfile:1-4` and each `tls` block | Let's Encrypt, Cloudflare API | Certificates for 6 host names | Yes | Estimate: under 100 calls each month. |
| 6 | `docker-compose.yml:117-126` | Cloudflare network | The tunnel | Yes | Continuous. A small number of long connections. All public app traffic uses them. No reputation risk. |
| 7 | `docker-compose.yml:128-155` | n8n vendor servers | Version check and usage data. The compose file does not disable them. | Yes | Estimate: tens of requests each day while n8n runs. From general knowledge of n8n defaults. Not verified. |
| 8 | n8n workflows in the database | Unknown | Unknown | Yes | Unknown. See open question 2. |
| 9 | `docker-compose.yml:157-168` | None | ntfy has no upstream server configured | No | Zero. |
| 10 | `docker-compose.yml:60-63` | Cloudflare D1 API, Resend API | Read and send mail | Yes | See `mail.md`. |
| 11 | `docker-compose.yml:64-67` | Mail servers of recipients, port 25 | Direct mail send when no Resend key exists | Yes | One session for each message. Use in production is unknown. Reputation risk. |
| 12 | `docker-compose.yml:81-99` | Redfin, Zillow, event sites | Scraping | Yes | See `scraper.md` and `scheduler.md`. No proxy setting exists. |
| 13 | `.github/workflows/ci.yml` | PyPI, vulnerability database, GitHub | Install scanners, audit dependencies | No. GitHub servers. | Three jobs for each push and pull request. |
| 14 | `.github/dependabot.yml` | PyPI, GitHub | Version checks | No. GitHub servers. | Weekly. |
| 15 | `tools/e2e.py:32-43` | Google Fonts, `unpkg.com`, OpenStreetMap tile server, and the APIs behind each tab | The browser in the scraper container loads the full UI | Yes | Estimate: 50 to 150 requests for each run. Manual runs only. |
| 16 | `tools/smoke.sh:14-27` | `127.0.0.1:8000`. `/weather` can cause one Open-Meteo request | API check | Yes, for the one weather request | 13 local requests for each run. Manual runs only. |

Conclusion: rows 1 to 6 and 13 to 16 are small and safe. The reputation risks are row 12 (scraping), row 11 (direct mail) and row 8 (unknown workflows). The infrastructure has no control that limits them:

- No proxy or egress setting.
- No network separation between containers.
- No switch in the compose file that stops the scheduler.

## 14. Code and ideas to use again

1. **Unraid data path rule** (`docker-compose.yml:14-18`). Keep database data in `/mnt/cache/appdata`, not in a named volume.
2. **Database health check with a start condition** (`docker-compose.yml:19-23`, `:68-70`).
3. **Memory limit and shared memory for a browser container** (`docker-compose.yml:97-98`). It protects Plex.
4. **Loopback-only host ports for internal APIs** (`docker-compose.yml:74`, `:95`).
5. **Cloudflare Tunnel with a token** (`docker-compose.yml:117-126`). No open port at home.
6. **Fixed dependency versions with a written reason** (`backend/requirements.txt:1-7`). Apply the same rule to images.
7. **CI job list** (`ci.yml`): gitleaks on full history, bandit, pip-audit, compose check. Add tests and an image build.
8. **Row-count floors after a deploy** (`smoke.sh:29-35`). Use them after the data move: 13,132 listings, 626,060 snapshots, 2,586 events, 3,652 campgrounds, 4,414 news items.
9. **Screenshot loop** (`e2e.py:28-45`): each tab, two themes, two widths, with console errors and failed requests.
10. **Design review rules** (`PROGRESS.md:193-197`): contrast, tap targets, one fix in each pass.
11. **Deploy order** (`PROGRESS.md:9-13`): backup, change, check, version number. Replace "copy files into a container" with an image build.
12. **Work rules for an agent** (build prompt lines 13-23 and 276-287).
13. **Android Auto notes** (build prompt lines 187-195). See section 8.3.
14. **Data rules** (build prompt lines 130-131 and 296-297): append-only history, `geography(Point,4326)`, GiST index, nearest-first operator.
15. **Start in a degraded mode when the database is absent** (build prompt lines 298-299, `main.py:1-6`).
16. **UI updates with no new app release** (`README.md:57-59`). Useful for both phone apps.
17. **Unraid icon labels** (`docker-compose.yml:5-6`).

## 15. Risks for the rebuild

- **R1. A restart sends scrape traffic from the home IP address.** `docker compose up -d` starts all seven containers. The scheduler starts with the backend. No variable in the compose file stops it (I11). Start `postgres` by name only. Rename the old compose file before work starts.
- **R2. A server restart can start the stack.** Each container has `restart: unless-stopped`. Unraid can also start a stack at boot. I did not verify the Unraid setting.
- **R3. The token in the git history (I1).** The old value must never become valid again.
- **R4. The repository cannot recreate the database (I3).** The live database is the only source of the schema. Make a full dump before each change.
- **R5. About 110 n8n tables share the schema.** A cleanup in place is a risk. Build a new database from new migrations and copy the Scout tables. First check for workflows that the owner wants as plain code.
- **R6. The secret key can be lost.** `SCOUT_SECRET_KEY` decrypts the `secrets` table (`services/secrets.py:13-18`, `services/auth.py:16-20`). If production did not set it, the key is the file `/app/secret.key` inside the stopped backend container. `docker compose down` deletes that container and the file. Copy the file first. If not, the owner must enter each stored API key again.
- **R7. Cloudflare configuration is not in the repository.** This includes the tunnel host rules, DNS records, Email Routing rules, the Worker deployment and the D1 database. `mail-worker/` holds only `worker.js`. Record each item before a change.
- **R8. The server files can differ from git.** The UI is a bind mount (`docker-compose.yml:78`). The old deploy method copied files into containers (`PROGRESS.md:10-11`). The APK file is on the server only, because `.gitignore` excludes `*.apk`. Compare the two before a person cleans the old server.
- **R9. The installed Android app depends on Caddy and the old host names** (`android.md:322`). It stops when Caddy stops. Plan the order: new app first, or accept a gap.
- **R10. Three containers and the tunnel.** The plan must state that the tunnel connector is a fourth process.
- **R11. The compose file runs on Unraid only.** It has absolute `/mnt/cache` paths and `file:///boot` labels. The rebuild needs a development variant.
- **R12. Old documents direct an agent to old rules.** The build prompt calls itself "the source of truth" (line 6) and says "don't re-litigate" (line 264). It requires n8n, ntfy, Tailscale-only access and the leg relay. Archive it and mark it as replaced.
- **R13. CI gives no baseline.** The rebuild needs a green pipeline with tests before the first change.
- **R14. No backup job is in the repository.** `PROGRESS.md:6` records one manual dump in June. The backup state of the 181 MB database is unknown.
- **R15. Database version.** A move from PostGIS 16-3.4 to a newer major version needs a dump and a restore. The same image can use the current data directory directly.
- **R16. Push for the iPhone.** The current push design is a WebSocket service on Android plus ntfy. An iPhone needs the Apple push service (general knowledge). The rebuild must decide if push is in scope.
- **R17. Shared host.** Plex and four other apps share 15 GB RAM. The scraper limit is 3 GB. A worker with no browser needs much less. Estimate: under 1 GB for app, worker and tunnel together. Not measured.

## 16. Open questions

1. What are the production values of `SCOUT_AUTH_REQUIRED`, `SCOUT_ORCHESTRATOR` and `SCOUT_SECRET_KEY`? Does `.env` replace the default CAPTCHA token?
2. Does the n8n database hold workflows? Does the owner want one of them as plain code?
3. Which address do the two phones use today? How does `app.scoutguide.net:8443` resolve: to the tunnel or to a tailnet address?
4. Does a phone subscribe to ntfy on port 8080? I found no evidence.
5. Does the router forward port 8443, 5678 or 8080 from the internet?
6. Does Unraid start the Scout stack at boot?
7. Does the Unraid host run another `cloudflared` or reverse proxy for other apps? Can the Scout tunnel use it?
8. Is a private admin path through Tailscale still necessary after the rebuild?
9. Does a scheduled backup of the database exist?
10. Which older features stay: campground availability alerts, the Invest, Neighborhoods and Explore pages, weather, and the flood, parks and schools data?
11. Are push notifications necessary on both phones?
12. Is CarPlay in scope?
13. Does the rebuild stay in the same GitHub repository with GitHub Actions?

## 17. Items not verified

- I did not read `.env`. Each statement about a default can differ from production.
- I did not inspect the Cloudflare dashboard, the DNS records or the home router.
- I did not start a container. Statements about behavior at start are from the code and the compose file.
- The statement about n8n vendor requests is from general knowledge of n8n defaults.
- The statement about who downloads the Unraid icons is not verified.
- RAM values are estimates. I measured nothing.
- The Android Auto statements in section 8.3 are statements of the old specification.
- The statement that ntfy sends with a non-ASCII title fail comes from `meta-routing.md`. I did not test it.
