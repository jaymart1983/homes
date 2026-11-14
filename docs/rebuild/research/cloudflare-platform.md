# Scout on Cloudflare: Containers, Workers, D1, Hyperdrive, R2 and the Unraid server

Research date: 2026-11-14.
Topic: can Scout run on Cloudflare, and is that better than the Unraid server?
Scope: research only. This report changes no code, no container and no DNS record.
Inputs: `design/subsystem-listings.md`, `design/subsystem-mail.md`, `design/proposal-data-first.md`, `design/proposal-least-ops.md`, `research/platform.md`, `research/realtyapi-test.md`, `research/egress.md`, `OWNER-DECISIONS.md`.

Labels: **Estimate** = a calculation or a judgment, not a published or measured value. **Not verified** = I did not find a primary source in this run.

Method and limits:

- I read Cloudflare, Neon, Supabase and Stalwart pages directly on 2026-11-14. Section 13 lists each URL.
- I sent no request to a listing portal or to the Redfin image host. I did not call RealtyAPI. I did not read `realtyapi`, `.env` files or `CREDENTIALS.local.txt`.
- I did not repeat the research of the input files. I use their facts and name the file.

---

## 0. Short answers to the owner questions

### Question 1: does RealtyAPI hold the photos, or only links to Redfin?

**Only links.** RealtyAPI does not host the pictures.

- Each RealtyAPI search row has `photoUrls.highRes[]` and `photoUrls.mediumRes[]`. Each URL points to `ssl.cdn-redfin.com` (`realtyapi-test.md` section 7).
- So each picture comes from the Redfin image host. The only question is which IP address asks for it.

**Would a bulk pull of all photos from the home IP address cause blocks? Probably yes. Do not do it.**

- 8,174 listings in the price band, with a median of 28 photos each, is about 229,000 photo URLs (calculation: 8,174 x 28 = 228,872).
- A pull of 229,000 pictures from one home address is far above normal use by one household (estimate). Redfin sits behind Amazon CloudFront with AWS WAF (`egress.md`, measured by DNS). WAF rate rules can block such a burst (estimate, I did not test it).
- The old scraper traffic to Redfin and Zillow is the probable cause of the Amazon restrictions. Redfin runs on Amazon CloudFront. A link between the two blocks is possible, but I did not verify it.
- The current design does not pull photos in bulk. The Cloudflare Worker on `img.scoutguide.net` fetches one picture only when a person opens it (`subsystem-listings.md` section 7.1). The Worker caches each picture for 30 days.
- With that design, the home IP address sends **zero** requests to the Redfin image host (`subsystem-listings.md` section 7.4).
- A bulk copy through the Worker is also a bad idea. Each Worker request carries the header `CF-Worker: scoutguide.net` (Cloudflare headers page). Redfin could link 229,000 requests to the domain and block the Worker path (estimate).
- Two users open far fewer pictures than 229,000. A guess is 50 to 300 pictures on a busy day (estimate). That is normal browsing volume, and it comes from Cloudflare addresses.
- Test T6 of `subsystem-listings.md` must still prove that the Redfin image host answers the Worker with HTTP 200.

### Question 2: should Scout move to Cloudflare?

**Not fully. Use a hybrid.** Keep the database, the app and the mail server on Unraid. Use Cloudflare for every part that faces the internet and holds no database. Section 11 gives the full reason. The short reasons:

1. **No persistent PostGIS database runs inside Cloudflare.** D1 and Durable Objects are SQLite with no PostGIS. A Container disk is "ephemeral by default". A full move thus needs an outside PostgreSQL service (Neon or Supabase), at about 19 to 25 USD each month (estimate).
2. **A full move costs about 47 to 63 USD each month in steady state** (estimate, section 7). That is above the 50 USD budget. The Unraid server is already paid for.
3. **Stalwart works badly in a Container.** It cannot receive SMTP or IMAP, it must run all day, and it keeps the outside database awake (section 4).
4. **The home IP risk can go to zero without a full move.** A small Cloudflare Worker can send each outbound data request for the Unraid worker (section 6). That costs 0 to 5 USD each month.
5. **Containers is a real product.** It became generally available on 2026-04-13 and needs Workers Paid (5 USD each month). It is the best fallback if the Unraid server stops being an option (section 11.3).

---

## 1. Question 1: Cloudflare Containers in November 2026

| Item | Fact | Source |
|---|---|---|
| Availability | Generally available since 2026-04-13: "Cloudflare Containers and Sandboxes are now generally available." | Containers changelog |
| Plan | "Available on Workers Paid plan." The Free plan shows N/A for memory, CPU and disk. | Containers overview, pricing page |
| Plan price | Workers Paid has "a minimum charge of $5 USD per month for an account". | Workers pricing page (updated 2026-11-13) |
| Included usage each month | Memory 25 GiB-hours (90,000 GiB-s). CPU 375 vCPU-minutes (22,500 vCPU-s). Disk 200 GB-hours (720,000 GB-s). | Containers pricing page (updated 2026-11-13) |
| Price above the included usage | Memory 0.0000025 USD for each GiB-s. CPU 0.000020 USD for each vCPU-s. Disk 0.00000007 USD for each GB-s. | Containers pricing page |
| Billing rule | Billed for each 10 ms that the instance runs. Memory and disk are billed on the provisioned size. CPU is billed on active use only (since 2025-11-21). Billing stops when the instance sleeps. | Pricing page, changelog |
| Other charges | Each container has a Durable Object, and the Worker handles the requests. Both are billed separately. Logs use Workers Logs. Snapshots are free during their beta. | Pricing page |
| Instance types | lite 1/16 vCPU, 256 MiB, 2 GB disk. basic 1/4 vCPU, 1 GiB, 4 GB. standard-1 1/2 vCPU, 4 GiB, 8 GB. standard-2 1 vCPU, 6 GiB, 12 GB. standard-3 2 vCPU, 8 GiB, 16 GB. standard-4 4 vCPU, 12 GiB, 20 GB. Custom types are possible. | Limits page |
| Limits for each instance | 4 vCPU, 12 GiB memory, 20 GB disk. Image size up to the disk size (20 GB). 50 GB image storage for each account. | Limits page |
| Persistent disk | None. "All disk is ephemeral by default." A restart gets a fresh disk from the image. | Lifecycle page, FAQ |
| State options | Snapshots (beta since 2026-09-30, only with the `durable_object` scheduling policy, immutable, 20 GB maximum, kept 30 days). R2 mounted with FUSE, but "you should not expect native SSD-like performance while using FUSE." | Limits page, FAQ, changelog |
| Cold start | "Container cold starts can often be in the 1-3 second range," based on image size and start code. | Lifecycle page, FAQ |
| Sleep | `setInactivityTimeout()` stops an idle container. Without a timeout, "Cloudflare stops the container shortly after the Durable Object becomes inactive." I found no default value. | Scaling and routing page |
| Run time | "Cloudflare does not stop a container instance after a fixed maximum runtime." But "Cloudflare does not guarantee that any container instance will run for a set period." Stop sequence: SIGTERM, up to 15 minutes, then SIGKILL. | FAQ |
| Memory | Out of memory gives an error and a restart. No swap. | FAQ |
| Inbound access | "A Container can only be accessed through its Durable Object." Requests reach it through a Worker. I found no inbound TCP or UDP path from the internet. | Lifecycle page |
| Outbound access | `enableInternet` is true by default. Then each host is reachable, and non-HTTP traffic goes directly to the internet. With `enableInternet: false`, only traffic that an outbound Worker handler intercepts can leave. Handlers can add secrets and enforce allow lists. | Outbound traffic page |
| Outbound body size | 100 MiB for each request body through an outbound handler. | Limits page |
| Network egress price | North America and Europe: 1 TB included each month, then 0.025 USD for each GB. | Pricing page |
| Egress IP addresses | **Not found.** The outbound traffic page and the FAQ do not name the source addresses. I found no static egress IP for Containers. Dedicated egress IPs exist only for Cloudflare One Gateway, for Enterprise users. | Outbound traffic page, search result for dedicated egress IPs |
| Placement | Regions ENAM, WNAM, EEUR, WEUR can be set (since 2026-04-05). After a sleep, a new start "may start in a different location". | Changelog, lifecycle page |
| Scaling | No built-in autoscaling yet. | FAQ |

---

## 2. Question 2: PostgreSQL with PostGIS on Cloudflare

### 2.1 Options inside Cloudflare

| Option | What it is | PostGIS? | Persistent? | Fit for Scout |
|---|---|---|---|---|
| D1 | SQLite as a service. Paid: 10 GB for each database. Free: 500 MB. | **No.** Supported extensions: FTS5, JSON, math functions. The page names no spatial extension. | Yes | **Not viable** for the current design. Each PostGIS query (radius, polygon, cluster rule) needs new code. The raw data explorer reads the PostgreSQL catalog. |
| Durable Objects with SQLite | One SQLite database in each object. 10 GB for each object on Paid. | **No.** The limits page names no extension. | Yes | **Not viable.** Same reasons as D1. |
| Hyperdrive | A connection pool and query cache for Workers. It is **not a database**. | Uses the PostGIS of the target database | n/a | **Useful link only.** Free plan: 100,000 queries each day. Paid: no query limit and no extra charge. It can reach a private database through Cloudflare Tunnel and Access. |
| Container with PostgreSQL on its disk | `postgis/postgis` in a Container | Yes, while it runs | **No.** "All disk is ephemeral by default." | **Not viable.** A restart loses the data. Snapshots are immutable copies, not a live disk. |
| Container with PostgreSQL on R2 through FUSE | Data directory on an R2 mount | Yes | Partly | **Not viable** (estimate). Cloudflare warns about FUSE performance. PostgreSQL needs `fsync` and fast random writes. Object storage gives neither. Data loss risk is high. |

**Result: no Cloudflare product gives a persistent PostGIS database.** An all-Cloudflare design needs an outside PostgreSQL service.

### 2.2 Outside PostgreSQL services with PostGIS

| Service | PostGIS | Free plan | Paid price | Fit |
|---|---|---|---|---|
| Neon | Yes: "can be installed on any Neon Project". | 1 GB storage for each project. 100 CU-hours for each project each month. Compute stops after 5 minutes idle, always. History 6 hours. | Launch: 0.106 USD for each CU-hour, 0.35 USD for each GB-month, no monthly minimum. Smallest compute 0.25 CU = about 1 GB RAM. | **Possible.** 0.25 CU running all month = 182.5 CU-hours = about 19.35 USD (calculation). Storage of 2 to 5 GB = 0.70 to 1.75 USD (estimate). |
| Supabase | Yes: enable the extension in the dashboard. Put it in the `extensions` schema. | 500 MB database. Project pauses after 1 week idle. 2 active projects. | Pro 25 USD each month. Includes a Micro compute (1 GB RAM) and 8 GB disk. Daily backups kept 7 days. | **Possible.** Fixed 25 USD. |
| Others (Crunchy Bridge, Aiven, AWS RDS and similar) | Not checked | Not checked | Not checked | Not researched in this run |

Important effects for Scout (estimates):

- The Neon Free plan does not fit. Stalwart and the job queue keep a connection open. Then compute does not stop, and 0.25 CU uses 182.5 CU-hours each month, above the 100 included. Scout data with raw records and mail metadata will also pass 1 GB.
- 1 GB RAM is small for PostGIS plus Stalwart plus the job queue. A 0.5 CU Neon compute costs about 38.70 USD each month (calculation).
- Procrastinate uses `LISTEN` and `NOTIFY`. Behavior on Neon (pooled connections, compute stop) is **not verified**.
- Data then lives with a third party. Backup still needs a nightly `pg_dump` to R2 for an exit path.

### 2.3 Hyperdrive and Workers VPC in a hybrid design

- Hyperdrive "can securely connect to your private databases using Cloudflare Tunnel and Cloudflare Access." The tunnel needs a TCP service for the database and an Access service token. The database must use TLS.
- Workers VPC also connects Workers to private services through a Tunnel, with HTTP and TCP. It is in beta and free for all Workers plans during the beta.
- Effect: a Worker can read the Unraid database if a later feature needs it. The recommended design does not need this. It adds a TCP route to the database, which is more attack surface (estimate).

---

## 3. Question 3: FastAPI on Cloudflare

### 3.1 Python Workers

| Fact | Source |
|---|---|
| Python Workers run on Pyodide (CPython compiled to WebAssembly) inside a V8 isolate. | How Python Workers work |
| Packages: pure Python packages and PyEmscripten packages from PyPI, and packages built into Pyodide. "WebAssembly support for Python packages is still in early stages." | Python packages page |
| FastAPI is named as a supported package. The page gives no limits for it. | Python Workers page, packages page |
| Memory: 128 MB for each isolate. CPU: 10 ms on Free, 30 s default and 5 min maximum on Paid. | Workers limits page |
| Deploy-time memory snapshots reduce cold starts. | How Python Workers work |
| Support for `psycopg`, `asyncpg`, `shapely` and raw sockets from Python: **not found**. | Packages page does not list them |

### 3.2 Which parts of the planned backend need a container

The planned backend is FastAPI, psycopg 3, Procrastinate, FastMCP and dbmate (`proposal-data-first.md` section 2.1).

| Part | Python Worker? | Reason |
|---|---|---|
| Job queue (Procrastinate) | **No. Container.** | A long-running process with `LISTEN`. A Worker has no long-running process. |
| Live updates (`NOTIFY` to server-sent events) | **No. Container.** | Needs a held database connection. |
| Database access with psycopg 3 and PostGIS SQL | **Not verified.** Container is safe. | psycopg needs `libpq` (C). No source confirms it on Pyodide. |
| Migrations (dbmate), `pg_dump` backup | **No. Container.** | Native binaries. |
| MCP server with OAuth (FastMCP) | **Not verified.** Container is safe. | Needs the database. FastMCP on Pyodide is not documented. |
| Mail client (JMAP to Stalwart), push listener | **No. Container.** | Held connection to Stalwart. |
| Listing collector (5 to 7 MB JSON pages, PostGIS filter) | Container | 128 MB memory and database writes (estimate). |
| Image proxy, Email Worker | **Yes. Workers.** | Already designed as JavaScript Workers. |
| Outbound request relay (section 6) | **Yes. Worker.** | Stateless pass-through. |
| Static web UI files (SvelteKit build) | **Yes. Workers static assets.** | Pages work even when the home server is offline. Price of static asset requests: not verified in this run. |

**Result:** a Python Worker cannot host the planned backend without a rewrite. On Cloudflare, the backend needs a Container. Only the stateless edge parts fit Workers.

---

## 4. Question 4: Stalwart in a Cloudflare Container

Design under test: Stalwart in a Container, data store in an outside PostgreSQL (Neon or Supabase), blob store in R2.

What works:

- Stalwart supports S3-compatible blob stores. The Stalwart page names Cloudflare R2 as a durable service, so `verifyAfterWrite` can be off.
- The data store can be PostgreSQL (`subsystem-mail.md` section 1, `mail-server.md`).
- JMAP is HTTP. A Worker can pass JMAP requests to the Container through its Durable Object. A WebSocket example exists for the push channel.
- Outbound submission to the relay on port 465 or 587 is a non-HTTP connection. With `enableInternet: true`, non-HTTP traffic goes to the internet. A port block for Containers is **not documented**. Test it first.

What breaks or gets worse:

| # | Problem | Effect |
|---|---|---|
| 1 | No inbound TCP. A Container is reachable only through its Durable Object. | No SMTP on port 25 and no IMAP. Inbound mail must come from the Email Worker as JMAP `Email/import` over HTTP. That is the T1 fallback path of `subsystem-mail.md`, with Junk filing in Scout code. The owner already dropped the phone mail app (`OWNER-DECISIONS.md`), so IMAP is not needed. |
| 2 | Ephemeral disk | Each setting, key and queue must be in the database or in environment values. A setting in a local file is lost at each restart. The exact list of Stalwart 1.x local files is **not verified**. |
| 3 | No guarantee of run time | Stalwart must run all day for the queue, retries and push. Cloudflare "does not guarantee that any container instance will run for a set period." Restarts cost 1 to 3 s, plus Stalwart start time (not measured). |
| 4 | Always-on cost | A basic instance (1 GiB) running all month costs about 6.35 USD memory plus 0.69 USD disk above the included usage, if it is the only container (calculation). |
| 5 | Outside database stays awake | Stalwart holds connections. Neon compute never stops. That is the main part of the 19.35 USD of section 2.2. |
| 6 | Latency | Each JMAP call reads PostgreSQL across providers. Full-text search runs in PostgreSQL. Slower than a local socket (estimate). |
| 7 | R2 outage | Stalwart answers "451" on writes, and stored messages cannot be read (Stalwart S3 page). |
| 8 | No audit of Stalwart 1.x in this mode | Stalwart 1.x is new (`subsystem-mail.md` section 2). Running it in a new host type adds a second unknown. |

**Result:** possible, but each problem adds work and cost. Stalwart on Unraid with the Email Worker and R2 pull path (`subsystem-mail.md`) is simpler.

---

## 5. Question 5: scheduled jobs on Cron Triggers, Queues and Workflows

Platform facts (Workers pricing and limits pages):

- Cron Triggers: 5 for each account on Free, 250 on Paid. CPU: 10 ms on Free. On Paid, 30 s for intervals below 1 hour, 15 min for 1 hour or more. Cron runs are billed as normal Worker requests.
- Queues: Free 10,000 operations each day, 24-hour retention. Paid 1 million operations each month included, then 0.40 USD for each million. Retention 4 days, up to 14.
- Workflows: Free 3,000 steps each day. Paid 500,000 steps each month included.
- Subrequests: 50 for each invocation on Free, 10,000 on Paid.

| Job | Volume (from the designs) | Cloudflare fit | Recommendation |
|---|---|---|---|
| RealtyAPI daily search refresh | About 15 requests, 5 to 7 MB each, daily at 04:30 | **Fits a Cron Trigger** that streams each page to R2 with no parse. 15 fetches plus 15 R2 writes = 30 subrequests, below 50 on Free. CPU for a stream with no parse is probably below 10 ms (estimate, test it). | Optional. Keep the Python job. Use the relay of section 6. Move to a Cron Trigger only if the owner wants refreshes while the home server is off. |
| RealtyAPI detail requests | 100 to 300 each day, budget counter in PostgreSQL | **Fits a Queue or a Workflow**, but the credit counter is in PostgreSQL (`subsystem-listings.md` section 8.1). A second counter at the edge doubles the budget logic. | Keep in the `worker` container. |
| Government pulls (Census ACS, FEMA, county ArcGIS, permits) | On demand per listing, plus periodic | Fits Workflows for paged ArcGIS reads. The PostGIS joins stay in the database. | Keep in the `worker` container. Send the HTTP requests through the relay. |
| Events, news RSS, OpenStreetMap places, weather | Daily or hourly | Fits Cron Triggers. | Keep in Python. Use the relay. |
| Mail ingest | Each 30 s, R2 list and get | The Email Worker already stores the mail in R2 (`subsystem-mail.md` section 5.1). A Queue message for each mail could replace the 30 s list. Queues HTTP pull consumers are **not verified** in this run. | Keep the design. Optional later: a Queue notice. |
| Reconcile, dedupe, photo AI review, alerts, `pg_dump` backup | Database work | No. Needs PostgreSQL and PostGIS. | `worker` container. |

**Result:** every outbound HTTP fetch can run on Cloudflare. Every step that touches PostGIS stays near the database. The cleanest split is a dumb relay at the edge, not a second copy of the job logic.

---

## 6. Question 6: egress addresses and the home IP risk

### 6.1 Facts

| Fact | Source |
|---|---|
| Each Worker subrequest by `fetch()` carries `CF-Worker: <zone name>`. For Scout the value is `scoutguide.net`. | Cloudflare HTTP headers page |
| For a Worker subrequest to another Cloudflare zone, `CF-Connecting-IP` is set to `2a06:98c0:3600::103`. | Cloudflare HTTP headers page |
| No Cloudflare page that I found names the source addresses of Worker subrequests to non-Cloudflare sites. Community posts and general knowledge say they come from shared Cloudflare-owned addresses. | Search results (not primary) |
| No Containers page names the egress addresses. No static egress IP is available for Containers. | Containers outbound traffic page, FAQ |
| A site on Cloudflare can block Worker subrequests from other zones with one WAF rule on `cf.worker.upstream_zone`. | Cloudflare WAF use case page (search result) |
| Workers cannot open outbound TCP on port 25. Outbound TCP to Cloudflare IP ranges is blocked. | Workers TCP sockets page |
| Cloudflare Developer Platform terms: use the services "in accordance with ... any applicable third-party terms." No clause about proxy use was found. | Developer Platform service terms (updated 2026-09-28) |
| Workers Paid has no charge for egress. | Workers pricing page |

### 6.2 Does Cloudflare egress remove the home IP risk?

- **Yes, for automated data requests.** If each outbound data request goes through a Worker, the target sees a Cloudflare address, not the home address.
- **No, for other traffic.** It does not cover a phone browser on home Wi-Fi, other programs on the home network, or the Tunnel connection to Cloudflare. Those are normal traffic and are not a reputation problem (estimate).
- **The risk moves to the domain.** Each Worker request names `scoutguide.net`. A site can block the zone or the account. The home address stays clean in that case.
- **Some sites block Cloudflare egress.** Sites on Cloudflare can block other-zone Workers with one rule. AWS WAF has managed IP lists for hosting providers (general knowledge, not verified in this run). Redfin is behind CloudFront and AWS WAF (`egress.md`). Cloudflare Browser Rendering always identifies as a bot (`egress.md`).
- **The current designs already remove the main risk.** The worker calls only APIs and public feeds through one allowlist module. It never contacts a portal (`subsystem-listings.md` section 6.4). An API call with a key is normal traffic (estimate).
- **Rule that stays:** Cloudflare egress does not make portal scraping acceptable. The portal terms still apply. The terms clause above repeats that.

### 6.3 Which data hosts need a test from a Worker

| Host class | Block risk from Cloudflare addresses (estimate) | Action |
|---|---|---|
| RealtyAPI | Low. Paid API with a key. | Test with one request. |
| Census, FEMA, county ArcGIS, permits | Low to medium. Some government sites use bot rules. | Test each host. Fall back to a direct call from Unraid for that host only. |
| Ticketmaster API, RSS feeds, NowPlayingUtah | Low to medium | Test each host. |
| Public Overpass servers | Medium. Shared addresses can hit rate limits. | Test. Keep the mirror fallback. |
| Redfin image host (image proxy) | Unknown | Test T6 of `subsystem-listings.md`. |

---

## 7. Question 7: monthly cost of three architectures

### 7.1 Architectures

- **A. All on Cloudflare.** App, worker and Stalwart as Containers (basic, 1 GiB). Database on Neon Launch (or Supabase Pro). Email Worker, image proxy, R2. The Unraid server runs no Scout part.
- **B. Hybrid.** Database, app, worker and Stalwart on Unraid (the four containers of `OWNER-DECISIONS.md`). On Cloudflare: Tunnel, Email Worker and R2, image proxy Worker, a new outbound relay Worker for all data requests, and optional static UI files.
- **C. All on Unraid as designed.** Same as B, without the relay Worker. The current designs already use the Email Worker, R2 and the image proxy on the Workers Free plan.

### 7.2 Cost table (USD each month)

Assumptions for A (estimates): Stalwart runs all month. The app runs 8 hours each day. The worker runs 2 hours each day. All three are basic instances (1 GiB, 4 GB disk).

| Item | A. All on Cloudflare | B. Hybrid | C. All on Unraid |
|---|---|---|---|
| Workers plan | 5.00 (Workers Paid is required for Containers) | 0 (Free). 5.00 if T2 of `subsystem-mail.md` fails or the relay exceeds 10 ms CPU. | 0 (Free). 5.00 if T2 fails. |
| Container memory above included | About 9.05 (3,708,000 GiB-s minus 90,000) | 0 | 0 |
| Container disk above included | About 0.99 | 0 | 0 |
| Container CPU above included | About 0.15 to 0.75 (estimate of active CPU) | 0 | 0 |
| Durable Objects for the containers | About 0 to 1 (estimate) | 0 | 0 |
| PostgreSQL with PostGIS | About 20.40 to 21.10 on Neon Launch (0.25 CU all month plus 3 to 5 GB). 38.70 or more at 0.5 CU. 25.00 on Supabase Pro. | 0 (Unraid) | 0 (Unraid) |
| R2 (mail, backups, optional cover photos) | 0 (inside the free tier, estimate) | 0 (estimate) | 0 (estimate) |
| Outbound mail relay (SMTP2GO free) | 0 | 0 | 0 |
| **Platform subtotal** | **About 36 to 38** (Neon 0.25 CU). **About 54 or more** at 0.5 CU. | **0 to 5** | **0 to 5** |
| RealtyAPI steady state (given) | 2 to 18 | 2 to 18 | 2 to 18 |
| Apple Developer Program (99 USD each year) | 8.25 | 8.25 | 8.25 |
| **Total, steady state** | **About 46 to 64. FLAG: at or above 50.** | **About 10 to 31** | **About 10 to 31** |
| First month with the RealtyAPI first load (code cap 50 USD for listing data, `subsystem-listings.md` section 5.5) | About 94 to 96. **FLAG: far above 50.** | About 58 to 63. **FLAG: above 50 in total**, but inside the owner split (50 for listing data plus Apple). | About 58 to 63. **FLAG**, same as B. |

Notes:

- The Unraid server, its power and the home internet already exist. I count their extra cost as 0 (estimate).
- Map tiles cost 0 USD in all three (OpenFreeMap, `proposal-data-first.md` section 0).
- Email costs 0 USD in all three, if T2 and T4 of `subsystem-mail.md` pass. If T2 fails, Workers Paid adds 5 USD.
- In A, the "other costs" are about 36 USD or more. The owner asked to keep other costs near zero. A fails that rule.

---

## 8. Question 8: comparison

| Criterion | A. All on Cloudflare | B. Hybrid | C. All on Unraid |
|---|---|---|---|
| Cost | 46 to 64 USD steady (flag). Two new paid vendors. | 10 to 31 USD | 10 to 31 USD |
| Home IP risk | None. No Scout traffic leaves the home. | **None for data requests.** Each data request leaves from Cloudflare. | Low. Only API and feed calls from home through the allowlist. No portal, no browser. |
| Operations work for one person | Medium to high. Wrangler deploys, Durable Object glue for each container, Neon account, container restarts with no guarantee, secrets in two places. No hardware work. | Low to medium. Current design plus one small Worker. | Low to medium. Current design. |
| Data ownership | Data at Neon or Supabase. Exit through `pg_dump`. | Data at home. Mail waits in R2 until ingest. | Same as B |
| Backup | Neon history (6 hours Free, up to 7 days Launch) plus a nightly `pg_dump` to R2 that Scout must build in a Container. | Nightly `pg_dump` to the array and to R2 (`platform.md` section 13) | Same as B |
| Raw data explorer | Works. Same PostgreSQL catalog. Each query crosses providers. | Works, local database | Works, local database |
| Offline risk of the home server | None for the home. New risks: Cloudflare and Neon outages, container restarts. | App is down while the home is down. Mail waits in R2. Static UI files and the photo proxy still work. A Cron Trigger can keep the listing refresh going (optional). | App is down while the home is down. Mail waits in R2. |
| Size of code changes against the current designs | **Large** (estimate 15 to 25 extra work days): Worker and Durable Object wrappers for 3 containers, cron to container starts, Stalwart inbound by JMAP import, Neon tests for Procrastinate, local development with Wrangler. | **Small** (estimate 1 to 3 extra work days): one relay Worker, a transport switch in `scout.egress`, tests for each host. | None |
| RAM on Unraid | 0 | Same as C. Fits beside Plex (estimate, `platform.md` section 4.6). | Same |
| Containers on the Unraid Docker page | 0 | 4 (db, app, worker, mail) | 4 |

---

## 9. The relay Worker of architecture B

Design sketch (not built, not tested):

1. One Worker `scout-egress` on a host such as `egress.scoutguide.net`. It has no public use.
2. The `worker` container sends each outbound data request to the relay. `scout.egress` changes only its transport. The allowlist, the deny list, the budget counter and the request log stay in Python (`subsystem-listings.md` sections 6.4 and 8.1).
3. The relay checks an HMAC signature or a Cloudflare Access service token on each call. It refuses a call with no valid token.
4. The relay holds its own copy of the host allowlist and the portal deny list. A host outside the list gets 403. This is a second guard.
5. The relay streams the response body back. It does not parse it. CPU stays low (estimate, test against the 10 ms Free limit).
6. API keys stay in the Python secret store. The relay forwards the header. Optional later: move the RealtyAPI key into a Worker secret.
7. Per-provider switch: a host that blocks Cloudflare addresses can be set to "direct" in `jobs.provider`. Then that host only is called from Unraid. Each "direct" host needs an owner yes.
8. Never run the relay with a plain `wrangler dev`. That runs it on the Mac and sends the requests from the home address. Use `wrangler dev --remote` or a deployed Worker (same rule as T6).

---

## 10. Owner tests before the decision is final

| # | Test | Pass condition | Result rule |
|---|---|---|---|
| CF1 | Deploy the relay Worker. Send 1 RealtyAPI request (1 credit) through it. | HTTP 200, same rows as a direct call, no `EXCEEDED_CPU` in the log | Pass: use the relay for RealtyAPI. Fail on CPU: Workers Paid (5 USD) or direct calls. |
| CF2 | Send 1 request to each government, event, news and place host through the relay. | HTTP 200 for each | Each failed host: set "direct" with an owner yes, or find another host. |
| CF3 | T6 of `subsystem-listings.md` (image proxy) | 5 of 5 current photo URLs load through the Worker | As in `subsystem-listings.md` |

---

## 11. Question 9: recommendation

### 11.1 Recommendation: B, hybrid

Run the database, the app, the worker and Stalwart on Unraid. Use Cloudflare for the edge parts: Tunnel, Email Worker and R2, image proxy, and one relay Worker for all outbound data requests. Optional: serve the static UI files from Workers static assets.

Reasons:

1. **It closes the home IP risk for data collection at 0 to 5 USD each month.** Each automated data request leaves from Cloudflare. The home address contacts no data source.
2. **It keeps PostGIS local.** No Cloudflare product holds a persistent PostGIS database. An outside service costs about 20 to 39 USD each month (section 2.2).
3. **It stays inside the budget.** Steady state is about 10 to 31 USD each month in total. A is about 46 to 64 USD.
4. **It is almost the current design.** The Email Worker, R2 and the image proxy are already in the designs. The relay is one small Worker and one transport switch in `scout.egress`.
5. **Mail stays simple.** Stalwart on Unraid needs no keep-alive tricks and no JMAP-only inbound path.
6. **Data stays at home.** The owner keeps full control of the database and the backups.

### 11.2 Fallback for a host that blocks Cloudflare: C for that host

If a data host refuses Cloudflare addresses, call that host directly from Unraid, through the same allowlist module. This is architecture C for that host only. It is acceptable for documented APIs and feeds. It is never acceptable for a listing portal.

### 11.3 Exit plan if the Unraid server stops being an option: A

If the home server must stop (a move to Utah, hardware failure, or a new rule from the internet provider), move to A:

- App and worker as Containers. Stalwart as a Container with inbound by JMAP import.
- Database on Neon Launch or Supabase Pro.
- Expect about 46 to 64 USD each month. This is above the budget. The owner must approve it.
- Keep the code ready for this path: one image for app and worker, settings in environment values, no local state on disk, mail ingest by HTTP (already the T1 fallback).

---

## 12. Key claims

1. RealtyAPI photo URLs point to `ssl.cdn-redfin.com`. RealtyAPI does not host the photos. Source: `realtyapi-test.md` section 7.
2. Cloudflare Containers is generally available since 2026-04-13 and needs Workers Paid (5 USD minimum each month). Source: https://developers.cloudflare.com/changelog/product/containers/
3. Container disk is ephemeral by default. A restart gets a fresh disk. Source: https://developers.cloudflare.com/containers/faq/index.md
4. A Container is reachable only through its Durable Object. Source: https://developers.cloudflare.com/containers/concepts/architecture/index.md
5. D1 supports only FTS5, JSON and math extensions. No spatial extension is named. Source: https://developers.cloudflare.com/d1/sql-api/sql-statements/
6. Neon Launch costs 0.106 USD for each CU-hour. The smallest compute is 0.25 CU. Source: https://neon.com/pricing
7. Container memory costs 0.0000025 USD for each GiB-second above 90,000 included. Source: https://developers.cloudflare.com/containers/pricing/
8. Each Worker subrequest carries `CF-Worker` with the zone name. Source: https://developers.cloudflare.com/fundamentals/reference/http-headers/
9. Workers cannot open outbound TCP on port 25. Source: https://developers.cloudflare.com/workers/runtime-apis/tcp-sockets/
10. Hyperdrive can reach a private PostgreSQL database through Cloudflare Tunnel and Access. Source: https://developers.cloudflare.com/hyperdrive/configuration/connect-to-private-database/

---

## 13. Sources

Cloudflare (read 2026-11-14):

- Containers overview: https://developers.cloudflare.com/containers/
- Containers page index: https://developers.cloudflare.com/containers/llms.txt
- Containers pricing (updated 2026-11-13): https://developers.cloudflare.com/containers/pricing/
- Containers limits and instance types: https://developers.cloudflare.com/containers/platform-details/limits/
- Container lifecycle: https://developers.cloudflare.com/containers/concepts/architecture/index.md
- Containers FAQ: https://developers.cloudflare.com/containers/faq/index.md
- Containers outbound traffic: https://developers.cloudflare.com/containers/configuration/outbound-traffic/index.md
- Containers scaling and routing: https://developers.cloudflare.com/containers/configuration/scaling-and-routing/index.md
- Containers changelog: https://developers.cloudflare.com/changelog/product/containers/
- Workers pricing (updated 2026-11-13): https://developers.cloudflare.com/workers/platform/pricing/
- Workers limits: https://developers.cloudflare.com/workers/platform/limits/
- Workers TCP sockets: https://developers.cloudflare.com/workers/runtime-apis/tcp-sockets/
- Python Workers: https://developers.cloudflare.com/workers/languages/python/
- Python Workers packages: https://developers.cloudflare.com/workers/languages/python/packages/
- How Python Workers work: https://developers.cloudflare.com/workers/languages/python/how-python-workers-work/
- Hyperdrive pricing (updated 2026-06-18): https://developers.cloudflare.com/hyperdrive/platform/pricing/
- Hyperdrive to a private database: https://developers.cloudflare.com/hyperdrive/configuration/connect-to-private-database/
- Workers VPC: https://developers.cloudflare.com/workers-vpc/
- D1 limits: https://developers.cloudflare.com/d1/platform/limits/
- D1 SQL statements and extensions: https://developers.cloudflare.com/d1/sql-api/sql-statements/
- Durable Objects limits: https://developers.cloudflare.com/durable-objects/platform/limits/
- R2 pricing: https://developers.cloudflare.com/r2/pricing/
- HTTP headers (`CF-Worker`, `CF-Connecting-IP`): https://developers.cloudflare.com/fundamentals/reference/http-headers/
- Block Worker subrequests from other zones (search result): https://developers.cloudflare.com/waf/custom-rules/use-cases/block-worker-subrequests/
- Dedicated egress IPs, Cloudflare One (search result): https://developers.cloudflare.com/cloudflare-one/traffic-policies/egress-policies/dedicated-egress-ips/index.md
- Developer Platform service terms (updated 2026-09-28): https://www.cloudflare.com/service-specific-terms-developer-platform/

Database services and Stalwart (read 2026-11-14):

- Neon pricing (updated 2026-11-04): https://neon.com/pricing
- Neon plans: https://neon.com/docs/introduction/plans
- Neon PostGIS: https://neon.com/docs/extensions/postgis
- Supabase pricing: https://supabase.com/pricing
- Supabase PostGIS: https://supabase.com/docs/guides/database/extensions/postgis
- Stalwart S3 blob store: https://stalw.art/docs/storage/backends/s3

Repository files: `docs/rebuild/research/realtyapi-test.md`, `docs/rebuild/design/subsystem-listings.md`, `docs/rebuild/design/subsystem-mail.md`, `docs/rebuild/design/proposal-data-first.md`, `docs/rebuild/research/platform.md`, `docs/rebuild/research/egress.md`, `docs/rebuild/OWNER-DECISIONS.md`.

## 14. Items not verified

- The source IP addresses of Worker subrequests and of Container egress. No primary page names them.
- A port block for outbound non-HTTP traffic from Containers.
- psycopg, asyncpg and FastMCP on Python Workers.
- Procrastinate `LISTEN` and `NOTIFY` on Neon.
- The CPU time of a pass-through relay on the Workers Free plan (10 ms).
- The price of static asset requests on Workers.
- Queues HTTP pull consumers.
- Stalwart 1.x local files that a Container restart would lose.
- AWS WAF managed lists that block hosting provider addresses, and a link between the Redfin blocks and the Amazon restrictions.

---

## Verification

Verification date: 2026-11-14. Method: I opened each primary source again. I did not trust the report text. I sent no request to a listing portal, to the Redfin image host or to RealtyAPI.

### Verdicts for the claims

| # | Claim | Verdict | Evidence |
|---|---|---|---|
| 1 | RealtyAPI photo URLs point to `ssl.cdn-redfin.com`. RealtyAPI does not host the pictures. | Confirmed | `realtyapi-test.md` section 7: "Photo host: `ssl.cdn-redfin.com`." Both the `islphoto` and the `bigphoto` URL patterns use that host. |
| 2 | Containers GA on 2026-04-13. They need Workers Paid, with a 5 USD minimum each month. | Confirmed | https://developers.cloudflare.com/changelog/product/containers/ (GA entry dated 2026-04-13). https://developers.cloudflare.com/containers/pricing/ (Workers Paid, 5 USD). https://developers.cloudflare.com/workers/platform/pricing/ ("a minimum charge of $5 USD per month"). |
| 3 | Container disk is ephemeral by default. A restarted instance gets a fresh disk. No guaranteed run time. | Confirmed | https://developers.cloudflare.com/containers/faq/index.md. Small precision: the FAQ says the fresh disk comes when an instance starts again after sleep. |
| 4 | A Container is reachable only through its Durable Object. Stalwart in a Container cannot receive SMTP or IMAP from the internet. | Confirmed | https://developers.cloudflare.com/containers/concepts/architecture/index.md: "end-users cannot make non-HTTP TCP or UDP requests to a Container instance." The page asks users who need inbound TCP or UDP to contact Cloudflare. No self-service path exists today. |
| 5 | D1 supports only FTS5, JSON and math. No spatial extension. | Corrected | https://developers.cloudflare.com/d1/sql-api/sql-statements/ names FTS5, JSON and math functions. The page says this list is a subset and points to the source code for the full list. So "only" is too strong. The page names no spatial extension (no SpatiaLite, R*Tree or geopoly). The conclusion "D1 cannot replace PostGIS" stays correct. |
| 6 | Neon Launch 0.106 USD for each CU-hour. Smallest compute 0.25 CU. All month about 19.35 USD. | Confirmed | https://neon.com/pricing (0.106 USD for each CU-hour, no monthly minimum). https://neon.com/docs/introduction/plans (table starts at 0.25 CU = 1 GB RAM; 1 CU is about 4 GB). Calculation: 0.25 x 730 h = 182.5 CU-hours x 0.106 = 19.35 USD. |
| 7 | Container memory 0.0000025 USD for each GiB-s above 90,000 included. One 1 GiB instance all month is about 6.35 USD. | Confirmed | https://developers.cloudflare.com/containers/pricing/ (25 GiB-hours included = 90,000 GiB-s). Calculation: 730 h x 3,600 = 2,628,000 GiB-s, minus 90,000 = 2,538,000 x 0.0000025 = 6.35 USD. True only if no other container uses the included amount. |
| 8 | Each Worker subrequest carries `CF-Worker` with the zone name. | Confirmed | https://developers.cloudflare.com/fundamentals/reference/http-headers/: the header is "added to all Worker subrequests sent via `fetch()`" and is "set to the name of the zone which owns the Worker". |
| 9 | Workers have no egress charge. Free plan: 100,000 requests each day, 10 ms CPU for each invocation. | Confirmed | https://developers.cloudflare.com/workers/platform/pricing/: "There are no additional charges for data transfer (egress) or throughput (bandwidth)." The same page also says "Requests to static assets are free and unlimited." This answers an item of section 14. |
| 10 | Hyperdrive connects Workers to a private PostgreSQL through Tunnel and Access. It is a connection pool, not a database. | Confirmed | https://developers.cloudflare.com/hyperdrive/configuration/connect-to-private-database/ (Tunnel, Access service token, TLS required). https://developers.cloudflare.com/hyperdrive/ ("global connection pooling" and query caching). |
| extra | Workers cannot open outbound TCP on port 25. | Confirmed | https://developers.cloudflare.com/workers/runtime-apis/tcp-sockets/: "By default, Workers cannot create outbound TCP connections on port 25". |

### Calculation check

| Calculation | Report value | Check | Result |
|---|---|---|---|
| Photo URLs: 8,174 x 28 | 228,872 | 228,872 | Correct |
| Neon 0.25 CU all month | 19.35 USD | 182.5 x 0.106 = 19.35 | Correct |
| Neon 0.5 CU all month | 38.70 USD | 365 x 0.106 = 38.69 | Correct |
| Neon storage 2 to 5 GB | 0.70 to 1.75 USD | x 0.35 | Correct |
| Section 4, one basic container: disk | 0.69 USD | 4 GB x 2,628,000 s = 10,512,000, minus 720,000, x 0.00000007 = 0.69 | Correct |
| A: memory | 9.05 USD | (730 + 240 + 60) h x 3,600 = 3,708,000, minus 90,000, x 0.0000025 = 9.05 (uses 30-day months for app and worker) | Correct |
| A: disk | 0.99 USD | 14,832,000 minus 720,000, x 0.00000007 = 0.99 | Correct |
| A: CPU | 0.15 to 0.75 USD | Implies about 30,000 to 60,000 active vCPU-s. That is 3 to 6 percent of the 927,000 vCPU-s that three basic instances could use. If all three were busy all the time, CPU would cost about 18 USD. | Estimate. Plausible for a mostly idle app. Not measured. |
| A: platform subtotal (Neon 0.25 CU) | 36 to 38 USD | 5 + 9.05 + 0.99 + 0.15..0.75 + 0..1 + 20.40..21.10 = 35.6 to 37.9 | Correct |
| A: total steady state | 46 to 64 USD | 35.6..37.9 + 2..18 + 8.25 = 46 to 64 | Correct for Neon 0.25 CU |
| A: total with Supabase Pro | not given | 5 + 9.05 + 0.99 + 0.15..0.75 + 0..1 + 25 + 2..18 + 8.25 = about 50 to 68 USD | **Error of omission.** Sections 11.3 and the summary say "Neon or Supabase, 46 to 64". With Supabase the range is about 50 to 68 USD. |
| A: total with Neon 0.5 CU | "54 or more" subtotal | 54 + 2..18 + 8.25 = about 64 to 80 USD | Not in the total row. Section 2.2 says 1 GB RAM is small, so this case is realistic. |
| A: total, section 0 | 47 to 63 USD | Section 7 says 46 to 64 | **Inconsistent** (small). |
| Outside database, section 11.1 | 20 to 39 USD | Neon 0.25 CU plus storage = 20.40 to 21.10. Neon 0.5 CU plus storage = 39.40 to 40.45. | Small error. Write "about 20 to 40 USD". |
| B and C total | 10 to 31 USD | 0..5 + 2..18 + 8.25 = 10.25 to 31.25 | Correct |
| First month, B and C | 58 to 63 USD | 50 + 8.25 + 0..5 | Correct |
| First month, A | 94 to 96 USD | 35.6..37.9 + 50 + 8.25 | Correct for Neon 0.25 CU |

### Weakest part of the recommendation

1. **The relay Worker gives little extra protection and adds a part.** Architecture C already sends no request to a listing portal. It calls only keyed APIs and public feeds. The cause of the old blocks was portal scraping. So the relay lowers a risk that is already low (estimate). The owner asked for a less complicated system. B and C are almost a tie. The relay should be optional, not a core part.
2. **All edge traffic names one zone and one account.** Each Worker request carries `CF-Worker: scoutguide.net`. The same account holds DNS, the Tunnel and inbound mail. Possible failures:
   - A data host blocks the zone. Then that feed stops (the fallback covers this).
   - The Redfin image host blocks the zone. Then all listing photos stop. The image proxy is the one Scout part that contacts a portal-owned host. The rule "never for a listing portal" does not cover it. Test T6 checks only that it works today, not that it stays allowed.
   - Cloudflare acts against the account for proxy use of third-party content. Then DNS, Tunnel and mail stop together. I found no clause that forbids the relay. The probability is low (estimate).
3. **The relay CPU on the Free plan is not tested.** If a stream of a 5 to 7 MB page uses more than 10 ms of CPU, B needs Workers Paid (5 USD). The report already shows this in its range.
4. **The exit plan cost is too low for its own assumptions.** Section 2.2 says 1 GB RAM is small. With Neon 0.5 CU or Supabase Pro, A costs about 50 to 80 USD each month, not 46 to 64.

### Does the recommendation stay correct?

Yes. Each core fact is confirmed. The one corrected claim (D1 extensions) does not change the result. No Cloudflare product gives a persistent PostGIS database. A Container cannot accept inbound SMTP or IMAP. A full move costs more than the budget. Two changes make it more exact:

- Mark the relay Worker as optional. Build C first. Add the relay only if a data host or the owner needs it.
- In the exit plan, state about 46 to 80 USD each month (Neon 0.25 to 0.5 CU, or Supabase Pro). That needs the owner's approval.
