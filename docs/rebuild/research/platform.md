# Platform design, job queue and raw data explorer

Research date: 2026-11-14.
Topic: three-container platform design, job queue and raw data explorer for the Scout Guide rebuild.
Scope: research only. This report changes no code and no container.

## 1. Short answer

1. Three Scout containers are sufficient: `db`, `app` and `worker`.
2. The Cloudflare Tunnel client (`cloudflared`) is a fourth, stock container. It holds no data and no Scout code. This is the recommended layout.
3. The count can be exactly three. Put the `cloudflared` program in the `app` image. This is the fallback layout.
4. Caddy is not necessary. Cloudflare supplies HTTPS. The tunnel sends plain HTTP to the app on a private Docker network.
5. ntfy is not necessary. I found no subscriber in the code. In-app notifications replace it.
6. Plain Python jobs and one "Jobs" page replace n8n.
7. Job queue: use Procrastinate 3.11 on Postgres. Add three small Scout tables for provider limits, schedules and run history.
8. Queue fallback: one hand-written queue table with `FOR UPDATE SKIP LOCKED`.
9. The worker opens no port. It connects out to Postgres, waits for a notification, and claims a job row.
10. Raw data explorer: build it into the app. It reads the Postgres catalog. Fallback: Adminer as an on-demand tool on the home network.
11. Migrations: use dbmate with plain SQL files. Fallback: plain SQL files with a small Python runner.
12. n8n tables: do not remove them in place. Create a new database and copy only a named list of Scout tables.
13. Backup: a nightly `pg_dump` from an Unraid schedule. Keep one copy on the array and one copy in Cloudflare R2.
14. Added monthly cost for all items in this report: 0 USD. The R2 part is an estimate. See section 14.

## 2. Method and limits

- I read `scout/docker-compose.yml`, `scout/caddy/Caddyfile` and `scout/backend/app/scheduler.py` fully.
- I also read the ntfy, n8n, notification, CAPTCHA proxy and scraper entry code, and the sibling reports in `docs/rebuild/`.
- I read vendor documentation, package indexes and license files. Section 20 lists each URL.
- The web search tool was not available. The workflow used all of its search budget before this task started. I made no search in "extended" mode.
- All external facts come from direct reads of vendor pages on 2026-11-14. Section 19 lists the items that I did not verify.
- I did not read `.env` files or `CREDENTIALS.local.txt`. I did not use SSH. I started no container.
- Each number that I did not read or measure has the label "estimate".
- This topic does not answer the question about map tile cost and email cost. The reports `map-ui.md` and `email.md` have that task.

## 3. Facts from the code

| Fact | Source |
|---|---|
| The compose file defines seven containers: `postgres`, `backend`, `scraper`, `caddy`, `cloudflared`, `n8n`, `ntfy`. | `scout/docker-compose.yml` |
| The tunnel sends public traffic to `backend:8000` directly. Caddy is not in that path. | `scout/backend/app/routers/captcha_proxy.py:3-6` |
| Caddy listens only on host port 8443. It serves six host names for private access. | `scout/caddy/Caddyfile`, `docker-compose.yml:108` |
| The job scheduler is one asyncio task inside the backend process. It calls the scraper by HTTP on port 9100. | `scheduler.py:72-94`, `main.py:33-34` |
| The block state of each lane is in process memory. The state does not survive a restart. | `scheduler.py:39-40` |
| The scraper runs an HTTP control API (9100) and a noVNC screen (6080). Both are inbound ports. | `scout/scraper/entrypoint.sh`, `scraper/app/main.py` |
| n8n uses the Scout database and the Scout database user. | `docker-compose.yml:140-144` |
| The default scheduling owner is `python`, not `n8n`. | `docker-compose.yml:55` |
| The repository holds no n8n workflow file. The n8n README says "Superseded". | `scout/n8n/flows/README.md` |
| Seven MCP tools, four backend routes and one UI tab control n8n. | `mcp_server.py:225-271`, `routers/n8n.py` |
| The backend sends a second copy of each alert to ntfy. The first copy goes to a table and a WebSocket. | `notifications.py:49-71` |
| The Android app has its own push service. Its comment says that it replaces the ntfy app. | `PushService.kt:32`, `AndroidManifest.xml:51` |
| The scraper code calls ntfy "optional" and says "if you ever subscribe". | `scraper/app/relay.py:48` |
| The backend uses the `asyncpg` driver and raw SQL. It has no ORM. | `backend/requirements.txt`, `backend/app/db.py` |
| The migration files are plain SQL (`002` to `014`). No runner applies them. | `scout/db/migrations/`, `docker-compose.yml:13` |
| Scout names its settings table `app_settings`. | `scout/db/migrations/005_settings.sql` |

## 4. Question 1: three containers and the tunnel client

### 4.1 The three Scout containers

| Container | Image | Function | Ports |
|---|---|---|---|
| `db` | `postgis/postgis:16-3.4` (the current image) | The one database. Scout data, login data, the job queue. | No host port. |
| `app` | Build from the repository (Python, FastAPI) | Web UI, REST API, MCP server, login, raw data explorer, notifications. It runs the migrations at start. | Port 8000 on the private Docker network only. |
| `worker` | Build from the repository (Python) | Runs all jobs: listing source, event feeds, places, news, maintenance. It is the "scraper" container. | None. It listens on no socket. |

Rules for this layout:

1. The `app` container never calls an external data source. It writes a job row.
2. The `worker` container is the only process that calls external data sources.
3. The `app` container never calls the `worker` container. Postgres is the only link between them.
4. All job state is in Postgres. A restart loses no state.
5. The worker needs no Chromium, Xvfb or noVNC if each source is an API or a feed. `listing-apis.md` and `events.md` recommend such sources.

PostgreSQL 16 has support until 2028-11-09 (postgresql.org versioning page). The same image can use the current data directory. A major upgrade is not necessary for the rebuild.

### 4.2 Where the Cloudflare Tunnel client runs

Cloudflare states that `cloudflared` opens outbound connections only and that the tunnel needs "no inbound ports or firewall changes". The service is "Available on all plans". Source: https://developers.cloudflare.com/tunnel/

| Placement | Description | Good | Bad | Fit |
|---|---|---|---|---|
| A. Separate stock container | The image `cloudflare/cloudflared` with one token. Six lines in the compose file. | Cloudflare documents this command. No custom code. A version change is one line. Logs are separate. | The Unraid Docker page shows four entries, not three. | Recommended |
| B. Inside the `app` image | The Dockerfile adds the `cloudflared` binary. A start script runs it next to the web server. | Exactly three containers. | Two processes in one container. The start script must stop the container if one process stops. Each `cloudflared` update needs an image build. | Fallback |
| C. A connector that the Unraid host already has | One tunnel can publish many host names. | Scout adds no connector. | Only possible if the owner already runs `cloudflared` for other apps. That connector must join the Scout network. | Possible. Not verified. |

Facts for the decision:

- The Docker command from Cloudflare is `docker run cloudflare/cloudflared:latest tunnel --no-autoupdate run --token <TUNNEL_TOKEN>`. Source: https://developers.cloudflare.com/tunnel/get-started/index.md
- Cloudflare supports `cloudflared` versions "within one year of the most recent release". Use an exact version tag and change it two times each year. Source: https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/downloads/
- Docker says that one service for each container is best practice, and that more than one process is acceptable. It names a wrapper script and a process manager as methods. Source: https://docs.docker.com/engine/containers/multi-service_container/
- "Anyone with the token can run the tunnel." Keep the token only in `.env`. Source: https://developers.cloudflare.com/tunnel/reference/tunnel-tokens/index.md
- Estimate: the connector uses less than 100 MB RAM. I did not measure it.

My recommendation is placement A. The connector is not a Scout part: it has no data, no code and no setting other than the token. If the owner wants exactly three entries on the Docker page, use placement B. Both placements give the same public behavior.

### 4.3 Networks

| Network | Members | Outbound internet | Purpose |
|---|---|---|---|
| `edge` | `cloudflared`, `app` | Yes | The tunnel reaches the app. The app reaches push, mail and AI services. |
| `data` (`internal: true`) | `app`, `db`, `worker` | No | Database traffic only. |
| `egress` | `worker` | Yes | The worker reaches the data sources. |

- Docker Compose: `internal: true` makes "an externally isolated network". Source: https://docs.docker.com/reference/compose-file/networks/
- The `db` container is only on `data`. It has no internet path and no host port.
- `cloudflared` cannot reach `db` or `worker`. They share no network.
- A published port is open "to the outside world" by default. The target publishes no port. An optional `127.0.0.1:8000` port permits a test from the server itself. Source: https://docs.docker.com/engine/network/port-publishing/
- `egress.md` recommends an outbound firewall in the worker. That firewall attaches to the `egress` network.

### 4.4 Compose sketch

This sketch shows the structure. It is not a tested file. Each value in `<...>` is a placeholder.

```yaml
name: scout
services:
  db:
    image: postgis/postgis:16-3.4
    env_file: .env                      # no default passwords in this file
    volumes:
      - /mnt/cache/appdata/scout/pgdata:/var/lib/postgresql/data
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U $$POSTGRES_USER"]
    networks: [data]
    restart: unless-stopped

  app:
    build: ./app                        # start script: dbmate up, then the web server
    env_file: .env
    depends_on: { db: { condition: service_healthy } }
    healthcheck:
      test: ["CMD", "python", "-m", "scout.healthcheck"]
    networks: [edge, data]
    restart: unless-stopped

  worker:
    build: ./worker                     # no ports, no HTTP server
    env_file: .env
    depends_on: { app: { condition: service_healthy } }
    mem_limit: 512m                     # estimate, with no browser
    networks: [data, egress]
    restart: unless-stopped

  cloudflared:                          # placement A
    image: cloudflare/cloudflared:<exact version>
    command: tunnel --no-autoupdate run
    environment: { TUNNEL_TOKEN: "${TUNNEL_TOKEN}" }
    depends_on: { app: { condition: service_healthy } }
    networks: [edge]
    restart: unless-stopped

networks:
  edge: {}
  data: { internal: true }
  egress: {}
```

Start order: `db`, then `app` (it applies the migrations), then `worker` and `cloudflared`. The worker starts only after the schema is current.

### 4.5 Database roles and schemas

The current system uses one superuser role and one `public` schema (`db-schema.md`, S1). The target separates them.

| Role | Used by | Rights |
|---|---|---|
| `scout_owner` | Migrations only | Owns all objects. |
| `scout_app` | `app` | Read and write on the app schemas. |
| `scout_worker` | `worker` | Read and write on the data schema and the job schema. No right on the login schema. |
| `scout_explorer` | Raw data explorer and MCP row tools | Read and write on the data schema. No right on the login schema. |
| `scout_readonly` | Free SQL from the explorer and from MCP | `SELECT` only, with a statement time limit. |

| Schema | Content |
|---|---|
| `core` | Listings, places, events, campgrounds, news, areas. |
| `auth` | Users, tokens, OAuth data, stored secrets. |
| `jobs` | Queue tables, provider limits, schedules, run history. |
| `ops` | Notifications, audit log, backup log, settings. |
| `public` | Extensions only (PostGIS). |

The schema names are a proposal. The data model report decides the final names.

### 4.6 Memory (estimate, not measured)

| Container | Estimate |
|---|---|
| `db` | 0.3 to 0.6 GB |
| `app` | 0.2 to 0.3 GB |
| `worker`, no browser | 0.1 to 0.3 GB |
| `cloudflared` | less than 0.1 GB |

The current scraper has a 3 GB memory limit and 1 GB of shared memory for Chromium (`docker-compose.yml:97-98`).

## 5. Question 2: is Caddy necessary with a Cloudflare Tunnel?

No.

- The Cloudflare routing page describes the HTTP service type: it "Proxies incoming HTTPS requests to your local web service over HTTP". Cloudflare holds the certificate. Source: https://developers.cloudflare.com/tunnel/concepts/routing/
- One tunnel can publish more than one host name. Each host name maps to one service address. The same page says this.
- The current public path already has no Caddy (`captcha_proxy.py:3-6`).

What Caddy does now, and what does that work in the target:

| Caddy function now | Target |
|---|---|
| HTTPS certificate for private host names on port 8443 | Not necessary. Phones use the public name at home too. |
| Send `app`, `mcp` and old host names to the backend | One public host name in the tunnel. The MCP server is a path of the app. |
| Send the CAPTCHA screen to the scraper | Removed. The target has no browser screen. |
| Remove frame headers for the n8n editor | Removed with n8n. |
| gzip | The app can compress its responses. |

Limits to know when the tunnel is the only entry:

1. Cloudflare returns error 524 if the app gives no HTTP response in 125 seconds. Only Enterprise plans can change this. Long work must be a job, not an open request. Source: https://developers.cloudflare.com/support/troubleshooting/http-status-codes/cloudflare-5xx-errors/error-524/
2. "WebSockets are supported on all Cloudflare plans." Cloudflare closes an idle WebSocket and can end a connection when it restarts servers. The app must send keepalive messages and connect again. Source: https://developers.cloudflare.com/network/websockets/
3. The app sees `cloudflared` as the client address. It must read the visitor address from the Cloudflare header and trust that header only from the `edge` network.
4. If Cloudflare has an outage, the app has no public path. A loopback port on the server permits a local test.

A reverse proxy becomes necessary again only for a private HTTPS host that does not use Cloudflare. The target has no such host.

## 6. Question 3: what the app code must do in place of n8n

Facts first: the Python scheduler already replaced n8n for schedules in June 2026. The default mode does not use n8n. The production value of `SCOUT_ORCHESTRATOR` is unknown.

| n8n function | Replacement in app code |
|---|---|
| Timers that start scrapes | Periodic tasks in the job queue. One `schedule` table that the UI can edit. |
| Retry after an error | Retry rules of the job queue, with a maximum attempt count. |
| Work "after the database": alerts, mail, summaries | Python functions that a job calls after it writes rows. Notification rows in the database. |
| Run history and error list | A `job_run` table and a "Jobs" page: schedule, next run, last result, error text. |
| Manual start of a workflow | A "Run now" button and an MCP tool. Both write a job row. |
| Activate and deactivate a workflow | An `enabled` switch on each schedule and each provider. |
| Timed call of `/scrapers/run-due` | Removed. The `scrapers` table has 0 rows. `scheduler.md` gives the verdict "drop". |
| Webhook pages (`pages` table) | Removed. The table has 0 rows. |

Code to remove with n8n:

- `services/n8n.py` and `routers/n8n.py`.
- Seven MCP tools (`mcp_server.py:225-271`).
- The Automations tab in the UI.
- The token scope `n8n` and the permission group `automations`.
- The login cookie for the parent domain (`routers/auth.py:42-46`). It exists only for the n8n single sign-on.
- The Caddy host `n8n.scoutguide.net` and the folder `/mnt/cache/appdata/scout/n8ndata`.

What the owner loses: a visual editor. Each new automation is a code change and a deploy. This agrees with the owner decision.

One step is necessary before the removal. The n8n tables can hold workflows that the owner made in the editor. The repository has none. Section 12 gives the export step.

## 7. Question 4: ntfy and Caddy in plain words

### 7.1 ntfy

- What it is: a small server for push messages. A program sends a short text to a "topic". A phone app that subscribes to the topic shows the text.
- Why it is here: the June 2026 design wanted phone alerts with no Google service.
- What it does now: the backend, the scraper and one MCP tool send it copies of alerts.
- Who receives them: I found no subscriber. The Android app uses its own WebSocket service and says that it replaces the ntfy app.
- iPhone fact: a self-hosted ntfy server cannot send to an iPhone directly. The ntfy documentation says to set `upstream-base-url` to `https://ntfy.sh`, which passes a signal to Apple. The wife would also need the ntfy app. Source: https://docs.ntfy.sh/config/

Verdict: remove.

Replacement:

1. A `notifications` table. The current code already writes one.
2. A live feed in the app over a WebSocket or server-sent events.
3. The worker writes the row and sends a Postgres `NOTIFY`. The app listens and sends the alert to connected clients.
4. Push to a locked phone is a function of the new mobile apps. `mobile.md` has that topic.

### 7.2 Caddy

- What it is: a web server that stands in front of an app. It holds the HTTPS certificate and passes each request to the applicable container.
- Why it is here: the June 2026 design had no public address. Phones used Tailscale. Caddy gave those private names a valid certificate.
- What it does now: it serves port 8443 for six private host names. The public address does not use it.

Verdict: remove. Cloudflare Tunnel replaces it. See section 5.

Effect of the removal: the installed Android app stops if it still uses the old address `scout.iamjason.net:8443` (`infra-docs.md`, R9). The rebuild replaces that app.

## 8. Question 5: Postgres job queue for Python

### 8.1 What this app needs

1. Two processes in two containers. The app adds jobs. The worker runs them.
2. Recurring schedules that survive a restart.
3. One job at a time for each data source, with a gap between jobs.
4. A request budget and an on/off switch for each data source, stored in the database.
5. A pause for a full data source after a block. The pause must survive a restart.
6. Retry with a delay, a maximum attempt count and a final "failed" state.
7. No second copy of the same job in the queue.
8. Recovery after a worker crash.
9. Run history that the UI and the MCP server can read.
10. No Redis and no new container.

The load is small. Estimate: fewer than 500 jobs each day.

### 8.2 Comparison

| Item | Procrastinate | PGQueuer | pgmq | APScheduler | Hand-written table |
|---|---|---|---|---|---|
| Latest version | 3.11.0, 2026-11-11 | 2.0.0, 2026-11-09 | Client 1.1.4, 2026-09-20. Server objects v1.10.0. | 3.11.3, 2026-06-28. Version 4 is alpha only (4.0.0a6, 2025-04-27). | Not applicable |
| Python | 3.10 or later | 3.11 or later | 3.10 or later | 3.8 or later | Any |
| Driver | psycopg 3 | asyncpg or psycopg 3 | psycopg 3. asyncpg is optional. | SQLAlchemy job store | The app driver |
| App adds, worker runs | Yes. Defer by task name. | Yes | Yes (send and read) | No. See the note. | Yes |
| Recurring schedules | Yes. `@app.periodic(cron=...)`. The database permits one defer for each period. | Yes. `@pgq.schedule`. State in `pgqueuer_schedules`. | No | Yes, in one process | Must write it |
| One at a time for each key | Yes. `lock`. | Yes. `concurrency_limit=1` for each entrypoint. | FIFO groups | No | Must write it |
| Rate limit option | No | No. Version 1.0 removed `requests_per_second`. | No | No | Must write it |
| Retry and backoff | Yes. Fixed, linear, exponential or a custom decision with `retry_at`. | Yes. Database retry with exponential backoff. | No. Visibility timeout only. | No | Must write it |
| No duplicate in the queue | Yes. `queueing_lock`. | Yes. `on_conflict="skip"`. | No | Job id only | Unique index |
| Crash recovery | Heartbeat each 10 seconds. A periodic task retries stalled jobs. | Heartbeat. Stalled jobs go back to the queue. | Message becomes visible again | Not for shared work | Must write it |
| History | `procrastinate_jobs` and `procrastinate_events`. It stores no task result. | Statistics log, dashboard, held failed jobs | Archive table | No | Own table |
| Schema changes | SQL files in the package. The owner applies them. | `pgq install` and `pgq upgrade` | SQL file or extension | Automatic table | Own migrations |
| Status label | "Production/Stable" | "Production/Stable" | Not read | Stable 3.x | Not applicable |
| Fit | Strong | Possible | Weak | Not viable as a queue | Possible |

Notes:

- **Procrastinate.** The documentation names periodic tasks, retries and task locks. A task lock gives this guarantee: "the second task cannot run before the first one has ended". Sources: https://procrastinate.readthedocs.io/en/stable/ and https://procrastinate.readthedocs.io/en/stable/howto/advanced/locks.html
- **Procrastinate, periodic tasks.** A worker defers the periodic jobs. If no worker runs, no periodic job starts. A run that is more than 10 minutes late does not start. The limit is a setting. Source: https://procrastinate.readthedocs.io/en/stable/howto/advanced/cron.html
- **Procrastinate, schema.** "It's your responsibility to keep track of which migrations have been applied". The files fit a plain SQL migration tool. The tables can live in a schema other than `public`. Sources: https://procrastinate.readthedocs.io/en/stable/howto/production/migrations.html and https://procrastinate.readthedocs.io/en/stable/howto/production/schema.html
- **PGQueuer.** It works with `asyncpg`, which the current code uses. The release page shows ten releases from 3 July to 9 November, from version 1.1.0 to version 2.0.0. Version 1.0 had 23 listed breaking changes. Version 2.0.0 is five days old. The project says that it follows semantic versioning from 1.0. Sources: https://janbjorge.github.io/pgqueuer/getting-started/upgrading/ and https://github.com/janbjorge/pgqueuer/releases
- **pgmq.** It is a message queue "Like AWS SQS", not a job system. It has no worker framework, no schedule and no retry rule. Plain SQL can install it, so it needs no new image. Source: https://github.com/pgmq/pgmq
- **APScheduler.** The FAQ asks how to share one job store among worker processes. The answer is "Short answer: You can't." It is a timer inside one process. It cannot move a job from the app container to the worker container. Version 4 would change this, but it is alpha since 2022. Sources: https://apscheduler.readthedocs.io/en/3.x/faq.html and https://pypi.org/pypi/APScheduler/json
- **Hand-written table.** `scheduler.md` section 14 has a full sketch: `provider`, `schedule`, `job`, `job_run` and one claim query. The PostgreSQL manual says that `SKIP LOCKED` "can be used to avoid lock contention with multiple consumers accessing a queue-like table". Source: https://www.postgresql.org/docs/16/sql-select.html

### 8.3 Recommendation for the queue

Use Procrastinate for the queue mechanics. Keep the Scout policy in three Scout tables.

| Part | Owner | Function |
|---|---|---|
| Claim, lock, retry, heartbeat, periodic start, wake by `NOTIFY` | Procrastinate | Tested library code. |
| `jobs.provider` | Scout | Switch, gap, daily request budget, monthly cost limit, pause after a block, block count. |
| `jobs.schedule` | Scout | Kind, area, interval, switch, next due time. The UI edits these rows. |
| `jobs.job_run` | Scout | One row for each attempt: result, request count, rows written, error text. |

How the parts work together:

1. One periodic task runs each minute. It reads the due `schedule` rows.
2. For each due row, it reads the provider state: enabled, not paused, budget not used.
3. It defers one job with `lock` = the provider key and `queueing_lock` = kind plus area.
4. The job calls the source adapter, writes rows, and writes one `job_run` row.
5. After a block, the job sets the pause on the provider. After a set count of blocks, it disables the provider and notifies the owner.
6. A second periodic task retries stalled jobs. A third task removes old finished jobs.

Reasons:

- The old hand-written queue had defects in exactly these mechanics. `scheduler.md` lists 13 defects, for example orphan rows and job chains that multiply.
- The provider policy is specific to Scout. No library in this comparison supplies a request budget.
- Procrastinate is a known cost: one more driver (psycopg 3), about four tables, and SQL files to apply at each library update.

Design rules that follow from the documentation:

- Do not defer a job with a lock for a time far in the future. Such a job holds the lock, and later jobs with that lock wait. Source: the locks page.
- Keep the schedule state in `jobs.schedule`, not only in a cron decorator. A due row stays due while the server is off. It then runs one time.
- The rebuild can use psycopg 3 for all database access. Then the project has one driver.

Fallback: the hand-written queue from `scheduler.md` section 14. It has no dependency. It needs about 300 lines and its own tests (estimate from that report).

## 9. Question 6: the scraper takes jobs from the database and opens no port

Design:

1. The worker starts a Python process. It starts no web server.
2. The worker connects out to `db:5432` on the `data` network with the role `scout_worker`.
3. The worker runs `LISTEN`. The app adds a job row. Postgres sends a notification. The worker wakes.
4. The worker claims one job row. A row lock with `SKIP LOCKED` prevents a second claim.
5. The worker calls the data source through the `egress` network.
6. The worker writes the result rows, the `job_run` row and, if necessary, a notification row.
7. The app shows the result. It reads the tables, or it listens for a notification.

Facts that support the design:

- `NOTIFY` is "a simple interprocess communication mechanism for a collection of processes accessing the same PostgreSQL database". A notification arrives only after the transaction commits. Source: https://www.postgresql.org/docs/16/sql-notify.html
- A notification is lost if the worker is not connected. The worker must also poll at an interval. Procrastinate and PGQueuer both do this.
- Containers on the same Docker network can reach each open port of each other. The control is therefore "the worker listens on nothing", not "the worker publishes nothing". Source: https://docs.docker.com/engine/network/port-publishing/

Controls that replace the old HTTP calls:

| Old | New |
|---|---|
| Backend calls `scraper:9100/scrape` | App inserts a job row |
| Backend calls the scraper for one photo or one detail page | Removed. The listing source must supply photos and facts with the listing. |
| `/health` on port 9100 | Heartbeat row in the database. A Docker `healthcheck` command reads its age. The app shows "worker last seen". |
| noVNC CAPTCHA screen on port 6080 | Removed |
| Stop all scraping | `enabled = false` on a provider, or one global pause row. The default after a new install is "paused". |

Conditions:

- The "no port" rule holds only with no browser screen. A CAPTCHA relay needs an inbound path. If a source needs a browser, use a remote browser or unblocker API over outbound HTTPS. `egress.md` recommends this.
- Give the worker its API keys as environment variables. Then the worker needs no right on the `auth` schema.
- A long job must not hold a database transaction open during network calls.

## 10. Question 7: the raw data explorer

### 10.1 Requirements for this app

1. View and edit all data tables. The owner asked for this.
2. One login. The explorer is for the administrator. The owner decides if the second user can edit.
3. It must work on a phone.
4. It must handle PostGIS points and JSONB columns. Most Scout tables have both.
5. It must never show password hashes, TOTP secrets, tokens or stored API keys.
6. It must add no container that runs all the time, and no Redis.
7. A manual edit must survive the next data pull.

### 10.2 Built-in explorer: how it must work

Read path:

- Read the table list, columns, types, primary keys, foreign keys and comments from the Postgres catalog (`information_schema` and `pg_catalog`). Write no code for each table.
- Show only the schemas in an allow-list: `core`, `jobs`, `ops`.
- Connect with the role `scout_explorer`. That role has no right on `auth`. A code defect then cannot show a secret.
- Give each table a grid: page size 100, sort, a filter for each column type, and a text search.
- Show a foreign key as a link to the parent row.
- Show a JSONB value as a tree. Show a geometry as latitude, longitude and a point on a small map.
- Offer "show this table on the map" for each table with a geometry column.
- Offer CSV and GeoJSON export.

Write path:

- Permit edits only on a table with a primary key.
- Build each statement from catalog names only. Quote each identifier. Send each value as a bound parameter.
- Give each column type its own input: switch, number, date, list of permitted values, JSON editor that rejects incorrect syntax, latitude and longitude.
- Verify that the row did not change after the user opened it.
- Write each change to `ops.audit_log`: user, time, table, key, old row, new row. This gives an undo.
- Mark the edited fields on the row. The worker must not replace a marked field. `db-schema.md` section 11.3 describes the provenance columns.
- Ask for confirmation before the removal of a row.

Shared use:

- The same functions serve the MCP row tools: list tables, describe a table, read rows, add a row, change a row. This gives target 1 (the AI reads and adds data).
- Free SQL uses the role `scout_readonly`, a time limit and a row limit. This replaces the weak `db_query` filter (`db-schema.md`, S2).

Estimate of the work: 400 to 600 lines of backend code and 600 to 900 lines of UI code. I did not measure this.

### 10.3 Comparison with ready-made tools

| Tool | Version and license | Works on the existing tables | Extra parts | Limits for this app | Fit |
|---|---|---|---|---|---|
| Built-in explorer | Scout code | Yes | None | Must write and test it | Strong |
| pgweb | MIT. Go, one binary. | Yes. The README lists table browse, SQL queries and export. It lists no row edit form. | One small process or container | Own HTTP basic login. `--readonly` flag. No Scout roles. | Possible, as a viewer on demand |
| Adminer | 6.3.0, 2026-11-03. Apache or GPL 2. One PHP file. | Yes. It can add, change and remove rows, change the structure and run SQL. | A PHP container | Login with a database user. The vendor advises to restrict access by IP address and to remove the tool after use. | Possible, as an editor on demand |
| NocoDB | Sustainable Use License 1.0 | Yes. External PostgreSQL 14 or later. Data edit is on by default. Schema edit is off by default. | A Node container and its own metadata database | Own users. PostGIS handling: not found. | Weak |
| Directus | Monospace Sustainable Core License 1.0. Free below 5 million USD revenue and 50 employees. | Yes. It adds `directus_` system tables to the database. | A Node container. Minimum 0.25 vCPU and 512 MB. Recommended 2 x 1 vCPU and 2 GB. | "Directus does not currently support using one database with multiple schemas." Own users and roles. | Weak |
| Mathesar | GPLv3. Public beta. | Yes. Access uses Postgres roles. | A web container and an internal database | For other types such as array and point: "Data entry is not yet supported". JSONB edit: not clear. | Weak |
| Teable | AGPL-3.0 community edition | Not found. The documents describe only its own tables. | Its own PostgreSQL and Redis. Minimum 2 cores and 4 GB RAM. | Redis is not permitted. | Not viable |
| Baserow | 2.4.3. MIT core. | No. It keeps its own tables. A data sync can copy a PostgreSQL table. | One image with PostgreSQL, Redis and Caddy inside | The owner would edit a copy, not the real table. | Not viable |

Sources: section 20, group "Raw data explorer".

Reasons for the built-in explorer:

- Each ready-made tool adds a container, a second login system, or both.
- No ready-made tool in this list knows the Scout rules: hidden secret columns, the audit log, and fields that the worker must not replace.
- The explorer functions are the same functions that the MCP server needs.
- PostGIS and JSONB are the usual column types in Scout. I found no statement that one of the tools edits both well.

Fallback: Adminer as an on-demand tool. Start it only when necessary, bind it to the home network, and never publish it through the tunnel. Use pgweb with `--readonly` if only a viewer is necessary.

Note on Directus: it could replace a large part of the app (API, roles, explorer, its own MCP server). That is a different architecture with a source-available license. It conflicts with "plain code in the app". I do not recommend it.

## 11. Question 8: migration tool

Current state: the repository cannot build the database. No runner applies the SQL files, and three live tables have no SQL file (`db-schema.md`, D1).

| Item | dbmate | Alembic | Plain SQL files with a runner |
|---|---|---|---|
| Version | 2.38.1 (9 November) | 1.20.1 | Own code |
| Language of a migration | Plain SQL with `-- migrate:up` and `-- migrate:down` | Python. Raw SQL is possible. | Plain SQL |
| Needs | One Go binary | SQLAlchemy 2.0 and Python 3.10 or later | About 50 lines of Python (estimate) |
| Record of applied files | Table `schema_migrations` | Table `alembic_version` | Own table |
| Transaction for each file | Yes. `transaction:false` is an option. | Yes | Must write it |
| Schema file for git | Yes. `dbmate dump` writes `schema.sql`. It needs `pg_dump`. | No | Must write it |
| Wait for the database at start | Yes (`wait`) | No | Must write it |
| Lock against two runs | `--migration-lock` (PostgreSQL, from v2.37.0) | No | Must write it |
| Fit | Strong | Weak | Possible |

Sources: https://github.com/amacneil/dbmate, https://github.com/amacneil/dbmate/releases, https://alembic.sqlalchemy.org/en/latest/front.html

Reasons for dbmate:

- The current migrations are plain SQL. The team already writes SQL by hand.
- The app has no SQLAlchemy models. The main Alembic function, automatic change detection, has no input here.
- `schema.sql` in git removes the "repository cannot build the database" defect. CI can build an empty database from the files and compare.
- The Procrastinate SQL files fit dbmate. Copy each file into a new migration at a library update.

Use:

1. Put the dbmate binary in the `app` image. Use an exact version.
2. The start script runs `dbmate --wait --no-dump-schema up` with the role `scout_owner`. Then it starts the web server.
3. A developer runs `dbmate dump` and commits `schema.sql`.
4. CI runs all migrations on an empty PostGIS container.

Fallback: plain SQL files and a small Python runner. The runner needs an advisory lock, one transaction for each file, and a version table.

## 12. Question 9: remove the n8n tables safely

### 12.1 Why a removal by name pattern is not safe

- n8n stores its tables in the schema `public` by default. Its table prefix is empty by default. Source: https://docs.n8n.io/hosting/configuration/environment-variables/database/
- The n8n documentation lists 24 tables. Some names are generic: `settings`, `user`, `role`, `project`, `variables`, `migrations`. Source: https://docs.n8n.io/hosting/architecture/database-structure/
- Scout has `app_settings`, `users` and `roles`. The names are near, but not equal.
- The live profile reports about 110 tables that are not Scout tables. The documentation lists 24. I did not find the reason for the difference. The exact list is unknown.
- The repository does not define three Scout tables: `users`, `secrets`, `us_states`. A rule "keep what the repository defines" would remove them.

Conclusion: never drop tables by name pattern. Use a named list of Scout tables and keep all other data until the new system is stable.

### 12.2 Recommended method: a new database

This agrees with `db-schema.md` section 12. The n8n tables never enter the new database. No `DROP TABLE` runs on live data.

1. Keep the old stack stopped. Only the database runs.
2. Copy the secret key file from the stopped backend container before a `docker compose down`. See `infra-docs.md`, risk R6.
3. Make a full dump of the old database with `pg_dump -Fc`. Make a roles dump with `pg_dumpall --globals-only`. Copy both files to a second device.
4. Verify the dump with `pg_restore --list`.
5. Record the non-Scout tables with the query in section 12.4.
6. Count the n8n workflows. Export them if the count is not zero. See section 12.4.
7. Create a new database in the same Postgres server. Apply the new migrations.
8. Copy only the named Scout tables into a `legacy` schema of the new database.
9. Fill the new tables from `legacy` with SQL migrations.
10. Compare row counts with the live profile: 13,132 listings, 2,586 events, 3,652 campgrounds, 4,414 news items.
11. Connect the new app to the new database. Do not change the old database.
12. After a period with no problem, for example 30 days, drop the old database. The full dump stays as the archive.
13. Archive and then remove `/mnt/cache/appdata/scout/n8ndata`. It holds the n8n encryption key. Stored n8n credentials are not readable without it.

`pg_dump` output loads into newer PostgreSQL versions. A file copy of the data directory does not. Source: https://www.postgresql.org/docs/16/backup-dump.html

### 12.3 Alternative: archive in place

Use this only if the owner wants to keep the current database.

1. Do steps 1 to 6 of section 12.2.
2. Run the foreign key query in section 12.4. The result must be empty.
3. In one transaction, create the schema `n8n_archive` and move each non-Scout table into it with `ALTER TABLE ... SET SCHEMA`.
4. Run the new app for the same period.
5. Dump the schema with `pg_dump -Fc -n n8n_archive`. Then run `DROP SCHEMA n8n_archive CASCADE`.

`SET SCHEMA` moves the table and "Associated indexes, constraints, and sequences owned by table columns". The step is reversible until the drop. Source: https://www.postgresql.org/docs/16/sql-altertable.html

Limit: types and functions that n8n created outside a table stay in `public`. Find them before the last step.

### 12.4 Read-only queries

List the tables that are not Scout tables:

```sql
WITH scout(name) AS (VALUES
  ('listings'),('listing_snapshots'),('campgrounds'),('sites'),
  ('availability_snapshots'),('availability_changes'),('events'),
  ('scrape_jobs'),('job_runs'),('campground_watches'),('itineraries'),
  ('listing_area_pulls'),('scrape_queue'),('event_watches'),('notifications'),
  ('app_settings'),('locations'),('api_tokens'),('collections'),
  ('collection_records'),('pages'),('scrapers'),('research_items'),
  ('research_events'),('news_items'),('roles'),('users'),('secrets'),
  ('us_states'),('spatial_ref_sys'))
SELECT c.relname AS table_name,
       pg_size_pretty(pg_total_relation_size(c.oid)) AS size,
       c.reltuples::bigint AS estimated_rows
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p')
  AND c.relname NOT IN (SELECT name FROM scout)
ORDER BY 1;
```

The list of 29 Scout tables comes from `db-schema.md` sections 4.1 to 4.3. `spatial_ref_sys` belongs to PostGIS. A person must read the result before a decision.

Find foreign keys between a Scout table and a non-Scout table. Use the same `scout` list:

```sql
SELECT con.conname, child.relname AS child_table, parent.relname AS parent_table
FROM pg_constraint con
JOIN pg_class child  ON child.oid  = con.conrelid
JOIN pg_class parent ON parent.oid = con.confrelid
WHERE con.contype = 'f'
  AND (child.relname  IN (SELECT name FROM scout))
   <> (parent.relname IN (SELECT name FROM scout));
```

Count and export the n8n workflows. The n8n container does not run, so its export command is not available. Plain SQL can read the table:

```sql
SELECT count(*) FROM workflow_entity;
SELECT row_to_json(w) FROM workflow_entity w;   -- psql -At, one JSON object for each line
```

`workflow_entity` is in the n8n table list. The n8n export commands are `n8n export:workflow --all` and `n8n export:credentials --all`. Source: https://docs.n8n.io/hosting/cli-commands/

## 13. Question 10: backup on Unraid

### 13.1 Facts

- The database is 181 MB. The data directory is on the cache drive at `/mnt/cache/appdata/scout/pgdata`.
- The repository has no backup job. One manual dump from June 2026 is on record (`infra-docs.md`, R14).
- `pg_dump` output is consistent, and `pg_dump` "does not block other operations on the database while it is working". Source: https://www.postgresql.org/docs/16/backup-dump.html
- A file copy is different: "The database server must be shut down in order to get a usable backup." Source: https://www.postgresql.org/docs/16/backup-file.html
- `pg_dump` does not include roles. `pg_dumpall --globals-only` does. Same source as the first fact.
- `pg_dump` cannot read a server that is newer than itself. The `pg_dump` inside the `db` container always has the same version as the server. Source: https://www.postgresql.org/docs/16/app-pgdump.html
- The Appdata Backup plugin for Unraid stops containers, archives their data folders and starts them again. The developer announced a feature freeze on 2025-07-01. Sources: https://forums.unraid.net/topic/137710-plugin-appdatabackup/ and https://github.com/Commifreak/unraid-appdata.backup
- The CA User Scripts plugin keeps scripts on the flash drive and can run them on a schedule. Source: https://forums.unraid.net/topic/48286-plugin-ca-user-scripts/
- Cloudflare R2 has a free amount of 10 GB of standard storage each month, 1 million Class A operations and 10 million Class B operations. Egress is free. Source: https://developers.cloudflare.com/r2/pricing/
- rclone can copy to R2 with the provider `Cloudflare`. Source: https://developers.cloudflare.com/r2/examples/rclone/

### 13.2 Options

| Method | Description | Limits | Fit |
|---|---|---|---|
| Nightly `pg_dump` from an Unraid schedule | A host script calls `pg_dump` inside the `db` container. It writes to an array share. A second step copies the file to R2. | Needs the User Scripts plugin or a cron entry on the host. | Strong |
| Appdata Backup plugin | Stops the containers and archives the appdata folder. | Short stop each night. The copy works only with the same PostgreSQL major version. Feature freeze. | Possible, as a second layer |
| Backup job in the app | A periodic job runs `pg_dump` from a Scout container. | Needs the PostgreSQL client in the image and a role that reads all tables. No backup if the app has a defect. | Possible |
| Backup container | A third-party image that runs `pg_dump` on a timer. | Adds a container. | Weak |
| File copy of the live data directory | Copy `pgdata` while Postgres runs. | Not a usable backup, as the manual says. | Not viable |
| WAL archive with point-in-time restore | pgBackRest or a similar tool. | Much work for a 181 MB database. Scout can pull most rows again. | Weak |

### 13.3 Recommended method

1. Each night, a host script runs `pg_dump -Fc` and `pg_dumpall --globals-only` inside the `db` container.
2. The script writes both files to an array share, for example `/mnt/user/backups/scout/`.
3. The script verifies the dump with `pg_restore --list`.
4. The script encrypts both files and copies them to an R2 bucket with rclone. The files hold password hashes and tokens.
5. The script keeps 7 daily, 4 weekly and 6 monthly files. It removes older files.
6. The script writes one row to `ops.backup_log`. The app shows a warning if the newest row is older than 36 hours.
7. One time each quarter, restore the newest dump into an empty database and compare row counts.
8. Keep the script in the repository. The Unraid schedule only calls it.

Sketch of the core step. The container and database names are examples:

```bash
docker exec scout-db pg_dump -U scout_owner -Fc scoutguide > "$DEST/scoutguide-$(date +%F).dump"
```

Estimates:

- One compressed dump: 30 to 60 MB. I did not measure it.
- Seventeen files of 60 MB are about 1 GB. This is less than the free 10 GB.
- Data loss in the worst case: the changes of one day.

The cache drive is not part of the parity array (general Unraid knowledge, not verified in this session). The array share and R2 give two more copies.

Fallback: the Appdata Backup plugin with the Scout containers in one group. It makes a cold file copy. The copy is valid because the plugin stops the server first. Use it only with the same PostGIS image version.

## 14. Cost

| Item | Monthly cost |
|---|---|
| Cloudflare Tunnel | 0 USD. "Available on all plans." |
| Procrastinate, dbmate, PostGIS, pgweb, Adminer | 0 USD. Open source. |
| Built-in explorer | 0 USD |
| Cloudflare R2 for backups | 0 USD (estimate: about 1 GB of the free 10 GB) |
| Total for this topic | 0 USD |

No option in this report costs more than the budget. This topic uses no part of the 50 USD listing budget.

## 15. Recommendation and fallback

### 15.1 Recommendation

1. Run `db`, `app` and `worker` as the three Scout containers. Run `cloudflared` as a fourth stock container.
2. Remove Caddy, ntfy and n8n.
3. Use Procrastinate for the queue, with the Scout tables `provider`, `schedule` and `job_run`.
4. The worker has no port. Postgres is its only link to the app.
5. Build the raw data explorer into the app. Share its functions with the MCP server.
6. Use dbmate for migrations.
7. Move the Scout data to a new database. Keep the old database as the rollback copy.
8. Make a nightly `pg_dump` from an Unraid schedule to the array and to R2.

### 15.2 Fallback

1. Exactly three containers: put `cloudflared` in the `app` image.
2. Queue: the hand-written queue table from `scheduler.md` section 14.
3. Explorer: Adminer on demand on the home network. pgweb if only a viewer is necessary.
4. Migrations: plain SQL files with a small Python runner.
5. n8n tables: move them to an archive schema in place, then drop that schema later.
6. Backup: the Appdata Backup plugin.

## 16. Key claims

| # | Claim | Source |
|---|---|---|
| 1 | The tunnel HTTP service "Proxies incoming HTTPS requests to your local web service over HTTP". Caddy is not necessary. | https://developers.cloudflare.com/tunnel/concepts/routing/ |
| 2 | `cloudflared` opens outbound connections only. The tunnel needs "no inbound ports or firewall changes" and is "Available on all plans". | https://developers.cloudflare.com/tunnel/ |
| 3 | Procrastinate 3.11.0 (2026-11-11) needs Python 3.10 or later and psycopg 3. It supplies periodic tasks, retries and locks. | https://pypi.org/pypi/procrastinate/3.11.0/json |
| 4 | APScheduler cannot share one job store among processes ("Short answer: You can't."). Version 4 is alpha only. | https://apscheduler.readthedocs.io/en/3.x/faq.html |
| 5 | PGQueuer 1.0 removed `requests_per_second` and had 23 breaking changes. Version 2.0.0 is from 2026-11-09. | https://janbjorge.github.io/pgqueuer/getting-started/upgrading/ |
| 6 | `SKIP LOCKED` "can be used to avoid lock contention with multiple consumers accessing a queue-like table". | https://www.postgresql.org/docs/16/sql-select.html |
| 7 | Teable needs Redis and at least 4 GB RAM. | https://help.teable.ai/en/deploy/docker |
| 8 | "Directus does not currently support using one database with multiple schemas." | https://directus.com/docs/self-hosting/requirements |
| 9 | n8n uses the schema `public` and no table prefix by default. Its tables include generic names such as `settings`, `user` and `role`. | https://docs.n8n.io/hosting/architecture/database-structure/ |
| 10 | A file copy of a running PostgreSQL server is not a usable backup. `pg_dump` output is consistent and loads into newer versions. | https://www.postgresql.org/docs/16/backup-file.html |

## 17. Risks

| # | Risk | Mitigation |
|---|---|---|
| R1 | A start of the old compose file starts scrape traffic again (`infra-docs.md`, R1). | Rename the old compose file. Start only the database by name. |
| R2 | The new worker starts jobs immediately after the first deploy. | The default state of each provider is "disabled". The owner enables each provider. |
| R3 | A library update changes the queue tables. | Use an exact Procrastinate version. Apply its SQL files as dbmate migrations. Read the release notes first. |
| R4 | The explorer shows or changes secret data. | A database role with no right on `auth`. An allow-list of schemas. An audit log. |
| R5 | A manual edit disappears at the next data pull. | Provenance columns and a field lock. |
| R6 | An AI client adds many jobs or changes many rows through MCP. | Queueing locks, provider budgets, typed tools, and the audit log. |
| R7 | The n8n removal also removes a Scout table. | The new-database method. No removal by name pattern. |
| R8 | The secret key file disappears with the old backend container. | Copy the file before `docker compose down`. |
| R9 | The tunnel token is in a tracked file. | Keep it only in `.env`. Give the compose file no default value for a secret. |
| R10 | A request to the app takes more than 125 seconds. | Move long work to a job. The MCP tool returns a job id. |
| R11 | Backups run, but a restore fails. | A restore test each quarter. A test with `pg_restore --list` each night. |
| R12 | A data source needs a browser and a CAPTCHA screen. | Use a remote unblocker API. Do not add an inbound port to the worker. |

## 18. Open questions

1. Does the owner want exactly three entries on the Docker page (placement B), or three Scout containers and one connector (placement A)?
2. Does the Unraid host already run a `cloudflared` connector for other apps?
3. How many rows are in the n8n table `workflow_entity`? Does the owner want one of those workflows as plain code?
4. What is the exact list of the non-Scout tables? The profile says about 110. The n8n documentation lists 24.
5. Did production use `SCOUT_ORCHESTRATOR=n8n`?
6. Does a selected data source need a local browser?
7. Can the second user edit rows in the raw data explorer, or only read them?
8. Are the CA User Scripts plugin and the Appdata Backup plugin installed? Does a backup of the appdata folder exist today?
9. Does the rebuild change the database driver from `asyncpg` to psycopg 3?
10. Are push notifications on a locked phone necessary? The answer decides the work that replaces ntfy.

## 19. Items not verified

- I made no web search. I could not compare more sources for each fact.
- I did not test a tool. Each statement about a tool comes from its documentation.
- PostGIS handling in pgweb, Adminer, NocoDB and Directus: not found on the pages that I read.
- pgweb row edit: the README lists no such function. I did not test the tool.
- Objects that Mathesar installs in a connected database: not found on the pages that I read.
- Hardware needs of NocoDB, Baserow and Mathesar: not found on the pages that I read.
- The free user limit of Cloudflare Access: not found. This report does not depend on it.
- The schedule options of the CA User Scripts plugin: the first forum post implies a schedule function. I did not read a list of the options.
- The current `cloudflared` version number: not read.
- The request body limit of the Cloudflare free plan: not read.
- The release dates on GitHub show a day and a month with no year. I assume 2026, because PyPI gives 2026 for the same versions.
- All RAM values, dump sizes and line counts are estimates.
- The statement about the Unraid cache drive and parity is general knowledge.

## 20. Sources

All pages read on 2026-11-14.

Cloudflare:

- https://developers.cloudflare.com/tunnel/
- https://developers.cloudflare.com/tunnel/concepts/routing/
- https://developers.cloudflare.com/tunnel/get-started/index.md
- https://developers.cloudflare.com/tunnel/configuration/
- https://developers.cloudflare.com/tunnel/reference/tunnel-tokens/index.md
- https://developers.cloudflare.com/tunnel/features/locally-managed-tunnels/configuration-file/index.md
- https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/
- https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/downloads/
- https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/configure-tunnels/cloudflared-parameters/origin-parameters/
- https://developers.cloudflare.com/support/troubleshooting/http-status-codes/cloudflare-5xx-errors/error-524/
- https://developers.cloudflare.com/network/websockets/
- https://developers.cloudflare.com/r2/pricing/
- https://developers.cloudflare.com/r2/examples/rclone/
- https://developers.cloudflare.com/cloudflare-one/access-controls/policies/

Docker:

- https://docs.docker.com/engine/containers/multi-service_container/
- https://docs.docker.com/reference/compose-file/networks/
- https://docs.docker.com/engine/network/port-publishing/

Job queue:

- https://pypi.org/pypi/procrastinate/json
- https://pypi.org/pypi/procrastinate/3.11.0/json
- https://procrastinate.readthedocs.io/en/stable/
- https://procrastinate.readthedocs.io/en/stable/howto/advanced/locks.html
- https://procrastinate.readthedocs.io/en/stable/howto/advanced/queueing_locks.html
- https://procrastinate.readthedocs.io/en/stable/howto/advanced/cron.html
- https://procrastinate.readthedocs.io/en/stable/howto/advanced/retry.html
- https://procrastinate.readthedocs.io/en/stable/howto/advanced/events.html
- https://procrastinate.readthedocs.io/en/stable/howto/basics/defer.html
- https://procrastinate.readthedocs.io/en/stable/howto/production/migrations.html
- https://procrastinate.readthedocs.io/en/stable/howto/production/schema.html
- https://procrastinate.readthedocs.io/en/stable/howto/production/retry_stalled_jobs.html
- https://procrastinate.readthedocs.io/en/stable/howto/production/delete_finished_jobs.html
- https://pypi.org/pypi/pgqueuer/json
- https://pypi.org/pypi/pgqueuer/2.0.0/json
- https://janbjorge.github.io/pgqueuer/
- https://janbjorge.github.io/pgqueuer/guides/concurrency-control/
- https://janbjorge.github.io/pgqueuer/guides/scheduling/
- https://janbjorge.github.io/pgqueuer/getting-started/upgrading/
- https://github.com/janbjorge/pgqueuer/releases
- https://github.com/pgmq/pgmq
- https://pypi.org/pypi/pgmq/json
- https://pypi.org/pypi/APScheduler/json
- https://apscheduler.readthedocs.io/en/3.x/userguide.html
- https://apscheduler.readthedocs.io/en/3.x/faq.html

PostgreSQL:

- https://www.postgresql.org/docs/16/sql-select.html
- https://www.postgresql.org/docs/16/sql-notify.html
- https://www.postgresql.org/docs/16/sql-altertable.html
- https://www.postgresql.org/docs/16/backup-dump.html
- https://www.postgresql.org/docs/16/backup-file.html
- https://www.postgresql.org/docs/16/app-pgdump.html
- https://www.postgresql.org/support/versioning/

Raw data explorer:

- https://github.com/sosedoff/pgweb
- https://github.com/sosedoff/pgweb/wiki/Usage
- https://www.adminer.org/en/
- https://github.com/nocodb/nocodb
- https://github.com/nocodb/nocodb/blob/master/LICENSE.md
- https://nocodb.com/docs/product-docs/data-sources/connect-to-data-source/
- https://github.com/teableio/teable
- https://help.teable.ai/en/deploy/docker
- https://github.com/baserow/baserow
- https://baserow.io/docs/installation/install-with-docker
- https://baserow.io/user-docs/data-sync-in-baserow
- https://github.com/directus/directus
- https://directus.com/docs/self-hosting/requirements
- https://directus.com/docs/configuration/database
- https://directus.com/docs/guides/data-model/collections
- https://github.com/mathesar-foundation/mathesar
- https://docs.mathesar.org/latest/administration/install-via-docker-compose/
- https://docs.mathesar.org/latest/user-guide/databases/
- https://docs.mathesar.org/latest/user-guide/data-types/
- https://github.com/smithyhq/sqladmin

Migration tools:

- https://github.com/amacneil/dbmate
- https://github.com/amacneil/dbmate/releases
- https://alembic.sqlalchemy.org/en/latest/front.html

n8n and ntfy:

- https://docs.n8n.io/hosting/configuration/environment-variables/database/
- https://docs.n8n.io/hosting/architecture/database-structure/
- https://docs.n8n.io/hosting/cli-commands/
- https://docs.ntfy.sh/config/

Unraid:

- https://forums.unraid.net/topic/137710-plugin-appdatabackup/
- https://github.com/Commifreak/unraid-appdata.backup
- https://forums.unraid.net/topic/48286-plugin-ca-user-scripts/

Repository files and sibling reports:

- `scout/docker-compose.yml`, `scout/caddy/Caddyfile`, `scout/backend/app/scheduler.py`
- `scout/backend/app/notifications.py`, `services/ntfy.py`, `services/n8n.py`, `routers/captcha_proxy.py`, `main.py`, `db.py`
- `scout/scraper/app/main.py`, `scout/scraper/entrypoint.sh`, `scout/scraper/app/relay.py`
- `scout/db/migrations/005_settings.sql`, `014_roles.sql`, `scout/n8n/flows/README.md`
- `docs/rebuild/code/infra-docs.md`, `scheduler.md`, `db-schema.md`
- `docs/rebuild/research/egress.md`, `listing-apis.md`, `events.md`, `mcp-gemini.md`

## Verification

Verification date: 2026-11-14. A second agent wrote this section. Its task was to prove each key claim wrong.

### Method and limits

- I opened each primary source again. I did not use the text of this report as evidence.
- I read the raw page text or the raw JSON for each claim. I did not rely on a summary.
- I used a second source for each claim where a second source exists.
- The web search budget of the workflow was fully used. I made no web search. I made direct reads of vendor pages, package indexes, public source code and the repository.
- I did not test a tool. I did not pull a container image. I did not connect to the live database.

### Verdicts

Result: 11 claims confirmed, 0 corrected, 0 refuted, 0 unverifiable. Three claims need a better source citation or an added limit. The table gives them.

| # | Claim | Verdict | Evidence | Evidence URL |
|---|---|---|---|---|
| 1 | The tunnel HTTP service type sends incoming HTTPS requests to the local web service over HTTP. Cloudflare holds the certificate, so Caddy is not necessary. | Confirmed | The words in the report agree with the service type table (page updated 2026-10-16). The routing page does not say who holds the certificate. The Universal SSL page says it: Cloudflare issues and renews free certificates for proxied host names. The repository agrees: the tunnel already points at `backend:8000`, and Caddy serves only port 8443. | https://developers.cloudflare.com/tunnel/concepts/routing/ and https://developers.cloudflare.com/ssl/edge-certificates/universal-ssl/ |
| 2 | `cloudflared` opens outbound connections only. The tunnel needs no inbound ports or firewall changes. It is available on all plans. | Confirmed | The overview page has all three statements. The get-started page adds that the server must reach Cloudflare on outbound port 7844. | https://developers.cloudflare.com/tunnel/ |
| 3 | Procrastinate 3.11.0 was uploaded on 2026-11-11. It needs Python 3.10 or later and psycopg 3. Its status label is Production/Stable. | Confirmed | Raw PyPI JSON: upload time 2026-11-11T08:13:56Z, `requires_python` `>=3.10`, dependency `psycopg[pool]`, classifier `Development Status :: 5 - Production/Stable`. The release is not yanked. | https://pypi.org/pypi/procrastinate/3.11.0/json |
| 4 | Procrastinate does not apply its schema migrations. The owner applies the SQL files that the package contains. | Confirmed | The page gives the task to the user. It shows `procrastinate schema --migrations-path` and a `psql` command for each file. The files are in the PyPI package. | https://procrastinate.readthedocs.io/en/stable/howto/production/migrations.html |
| 5 | APScheduler cannot share one job store among processes. Version 4 has only alpha releases, the newest from 2025-04-27. | Confirmed | The FAQ answer agrees word for word. Raw PyPI JSON: the 4.x releases are 4.0.0a1 to 4.0.0a6. The newest is 4.0.0a6 from 2025-04-27T08:36:20Z. The newest stable release is 3.11.3 from 2026-06-28. | https://apscheduler.readthedocs.io/en/3.x/faq.html and https://pypi.org/pypi/APScheduler/json |
| 6 | PGQueuer 1.0 removed `requests_per_second` and `serialized_dispatch` and listed 23 breaking changes. Version 2.0.0 was uploaded on 2026-11-09. | Confirmed | The upgrade page names both removals and refers to a list of 23 numbered changes. `RELEASE.md` has that list: item 5 and item 12 are the two removals, and item 23 is the last. Raw PyPI JSON: 2.0.0 uploaded 2026-11-09T08:35:13Z. | https://janbjorge.github.io/pgqueuer/getting-started/upgrading/ and https://raw.githubusercontent.com/janbjorge/pgqueuer/main/RELEASE.md and https://pypi.org/pypi/pgqueuer/json |
| 7 | The PostgreSQL manual says that `SKIP LOCKED` can prevent lock contention for a queue-like table with many consumers. | Confirmed | The words in the report agree with the manual. The same sentence has a limit: skipped rows give an inconsistent view, so the option is not for general work. A job claim query is the permitted use. | https://www.postgresql.org/docs/16/sql-select.html |
| 8 | Directus does not support one database with multiple schemas. Teable needs Redis and at least 4 GB RAM. Mathesar does not support data entry for types such as array and point. | Confirmed | Directus: the sentence is on the requirements page. Teable: the Docker page gives 4 GB RAM and 2 cores as the minimum. The environment page marks the Redis URI as required. Mathesar: array and point are in a group with no data entry. | https://directus.com/docs/self-hosting/requirements and https://help.teable.ai/en/deploy/docker and https://help.teable.ai/en/deploy/env and https://docs.mathesar.org/latest/user-guide/data-types/ |
| 9 | n8n stores its tables in the schema `public` with no table prefix by default. Its documented tables include `settings`, `user`, `role` and `migrations`. | Confirmed | The structure page lists 24 tables, and the four names are in the list. That page does not give the schema or the prefix. The environment variables page gives them: `DB_POSTGRESDB_SCHEMA` has the default `public`, and `DB_TABLE_PREFIX` has no default. The n8n source code agrees. The Scout compose file sets neither variable. | https://docs.n8n.io/hosting/architecture/database-structure/ and https://docs.n8n.io/hosting/configuration/environment-variables/database/ and https://raw.githubusercontent.com/n8n-io/n8n/master/packages/%40n8n/config/src/configs/database.config.ts |
| 10 | A file copy of a running PostgreSQL server is not a usable backup. `pg_dump` output is consistent, does not block other operations, and loads into newer versions. | Confirmed | The file backup page says that the server must be shut down. The dump page has the three `pg_dump` statements. The limits below apply. | https://www.postgresql.org/docs/16/backup-file.html and https://www.postgresql.org/docs/16/backup-dump.html |
| 11 | Cloudflare returns error 524 if the origin gives no HTTP response in 125 seconds. Only Enterprise plans can change the limit. Long work must be a job. | Confirmed | The error page and the connection limits page (updated 2026-11-13) both give 125 seconds for the Proxy Read Timeout. The limits table says that only Enterprise zones can change it. The error page recommends that clients poll the status of a large job. | https://developers.cloudflare.com/support/troubleshooting/http-status-codes/cloudflare-5xx-errors/error-524/ and https://developers.cloudflare.com/fundamentals/reference/connection-limits/ |

### Limits and additions to the confirmed claims

- Claim 1: Universal SSL on a full setup covers the root domain and first-level subdomains only. `app.scoutguide.net` is covered. A deeper name, for example `mcp.app.scoutguide.net`, is not covered at no cost. Use first-level names or a path. Source: https://developers.cloudflare.com/ssl/edge-certificates/universal-ssl/limitations/
- Claim 3: Procrastinate 3.11.0 was three days old on the verification date. Version 3.10.0 is from 2026-09-23. Use an exact version in the requirements file.
- Claim 6: the `main` branch of PGQueuer has a section for v2.0.1 as the next release. PyPI did not have 2.0.1 at the time of the check.
- Claim 8: the Mathesar page puts `json` and `jsonb` in the same group as array and point. Section 10.3 says "JSONB edit: not clear". The correct statement is that Mathesar does not support data entry for JSONB. This makes the "Weak" fit of Mathesar more certain.
- Claim 9: section 16 gives the structure page as the source for the defaults. The correct source for the defaults is the environment variables page. Section 12.1 already gives it.
- Claim 10: the manual says that `pg_dump` output can "generally" load into newer versions. The no-block statement has an exception for operations that need an exclusive lock, for example most forms of `ALTER TABLE`. The statement about newer versions is on the dump page, not on the file backup page. The manual permits one file method for a running server: a frozen, atomic snapshot of the full volume. A plain copy with `tar`, `cp` or `rsync` stays not usable.
- Claim 11: the limits page has a note for Cloudflare Tunnel. For a published application, the Cloudflare timeouts and the `cloudflared` origin timeouts both apply. The shorter one applies first. The same table gives a Proxy Write Timeout of 30 seconds that no plan can change.

### Other facts that I checked

These facts are not in the key claims list. The recommendation depends on them.

| Fact in the report | Result | Evidence URL |
|---|---|---|
| PostgreSQL 16 has support until 2028-11-09. | Confirmed. The current minor release is 16.16. | https://www.postgresql.org/support/versioning/ |
| The image `postgis/postgis:16-3.4` is the correct image for the target. | Correction. Docker Hub shows the last update of this tag as 2024-10-14. The tag does not receive new PostgreSQL minor releases. The tags `16-3.5` (2026-08-31) and `16-3.6` (2026-10-26) are current. Estimate: the `16-3.4` image holds a minor release from 2024. I did not pull the image. | https://hub.docker.com/v2/repositories/postgis/postgis/tags/16-3.4 |
| dbmate 2.38.1 is from 9 November. It has `--migration-lock`, `--wait` and `--no-dump-schema`. | Confirmed. GitHub gives 2026-11-09 for v2.38.0 and for v2.38.1. The README lists the three options. I did not verify "from v2.37.0". | https://github.com/amacneil/dbmate/releases |
| R2 has a free amount of 10 GB, 1 million Class A operations and 10 million Class B operations. Egress is free. | Confirmed. Addition: the account needs an R2 subscription, and the owner must complete a checkout step to add it. Usage above the free amount has a cost. | https://developers.cloudflare.com/r2/pricing/ and https://developers.cloudflare.com/r2/get-started/ |
| The Procrastinate tables can live in a schema other than `public`. | Confirmed. The only method is the `search_path` option of the connector. Each dbmate copy of a Procrastinate SQL file must set the same `search_path`. | https://procrastinate.readthedocs.io/en/stable/howto/production/schema.html |
| The repository does not define `users`, `secrets` and `us_states`. | Correction. `scout/db/states.py:34` creates `us_states`. It is a seed script, not a migration. I found no definition of `users` or `secrets` in the `.sql`, `.py` and `.sh` files below `scout/`. | Repository |
| The list in section 12.4 has 29 Scout tables. | Confirmed. 26 tables are in SQL files. `us_states` is in `states.py`. `users` and `secrets` are only in the live database. No table that the repository defines is absent from the list. | Repository |
| The tunnel points at `backend:8000`. Caddy serves only port 8443. | Confirmed. | `scout/backend/app/routers/captcha_proxy.py:3-4`, `scout/docker-compose.yml:108`, `scout/caddy/Caddyfile` |
| The compose file gives n8n the Scout database and the Scout user. | Confirmed. The file sets no schema and no table prefix for n8n. | `scout/docker-compose.yml:140-144` |

### Effect on the recommendation

The recommendation stays correct. No key claim was refuted or corrected.

Make these small changes in the plan:

1. Keep `postgis/postgis:16-3.4` only for the data move. Then change the `db` image to a current PostgreSQL 16 tag, for example `16-3.6`. Run the PostGIS extension update after the change. The data directory stays valid, because the PostgreSQL major version does not change.
2. Add the R2 subscription to the Cloudflare account before the first backup. The cost stays 0 USD while the usage is below the free amount (estimate: about 1 GB of 10 GB).
3. Use first-level host names under `scoutguide.net`, or one host name with paths. Then the free certificate applies.
4. In section 10.3, change the Mathesar text for JSONB to "data entry is not supported".
5. In section 12.1, change the list of tables with no repository definition to `users` and `secrets`.

Items that stay not verified:

- The exact PostgreSQL minor release in the `16-3.4` image.
- The count and names of the non-Scout tables in the live database.
- All RAM values, dump sizes and line counts in this report. They stay estimates.
