# Phase 0 record

This file records the results of the owner runs in phase 0. It goes into git.

Rules:

- Do not write a secret value, a passphrase or the home IP address here. A SHA-256 value is not a secret.
- Write each value from the command output. Do not estimate.
- Write `not run` and a reason when a step did not run.

Part 1 is P0-01 (runbook `docs/rebuild/runbooks/phase0-protect.md`). Part 2 is P0-08b (deploy).

---

## Part 1. P0-01: protect and record

### 1.1 Run data

| Field | Value |
|---|---|
| `STAMP` used | |
| Date and time of the start (local) | |
| Date and time of the end (local) | |
| Unraid version | |
| `openssl version` on Unraid | |

### 1.2 Inventory (step A2)

| Container | Image | Status before the run |
|---|---|---|
| `scout-postgres-1` | | |
| `scout-backend-1` | | |
| `scout-scraper-1` | | |
| `scout-caddy-1` | | |
| `scout-n8n-1` | | |
| `scout-ntfy-1` | | |
| `scout-cloudflared-1` | | |

- Size of `/mnt/cache/appdata/scout/pgdata`:
- Other large folders in `/mnt/cache/appdata/scout` (more than 500 MB):

### 1.3 Autostart and compose file (owner action 0.1, steps A3 and A4)

| Check | Result |
|---|---|
| Restart policy `no` on all 7 containers (count of lines that end with `no`) | |
| Unraid autostart file had Scout entries (yes or no, action) | |
| Compose Manager autostart (yes, no or plugin absent, action) | |
| User Scripts or `/boot/config/go` start the stack (yes or no, action) | |
| Old compose file name, new name | |
| Old wrapper `dc`, new name | |
| `docker compose -p scout config` in the old folder shows `no configuration file provided` | |

### 1.4 Secret key (owner action 0.2, step A5)

| Field | Value |
|---|---|
| Key source (`file` `/app/secret.key`, `env` `SCOUT_SECRET_KEY`, or `none`) | |
| `SCOUT_SECRET_KEY` set in the container environment (0 or 1) | |
| Size of `secret.key` in bytes | |
| SHA-256 of the key | |
| `.env` copied to `work/env.v1` (yes or no) | |

### 1.5 Container file copies (step A6)

| Container | Changed paths (`docker diff`) |
|---|---|
| backend | |
| scraper | |
| caddy | |
| n8n | |
| ntfy | |
| cloudflared | |

- `container-app-<STAMP>.tgz` entry count:

### 1.6 Database checks and dumps (owner action 0.3, steps A7 to A9)

| Field | Value |
|---|---|
| Image of `scout-postgres-1` | |
| PostgreSQL version | |
| PostGIS version | |
| Database user name (`POSTGRES_USER`) | |
| Database name (`POSTGRES_DB`) | |
| Databases in the cluster | |
| `listings` count in the live database | |

Dump files in `/mnt/user/backups/scout-v1/work/`:

| File | Size (bytes) | SHA-256 | `pg_restore --list` exit | Entries | TABLE DATA entries |
|---|---|---|---|---|---|
| `scout-<STAMP>.dump` | | | | | |
| `globals-<STAMP>.sql` | | | n/a | n/a | n/a |

Restore test (step A9):

| Field | Value |
|---|---|
| `pg_restore` exit code | |
| Error lines other than `already exists` (count and short text) | |
| `listings` | |
| `listing_snapshots` | |
| `users` | |
| Test container removed (yes or no) | |

### 1.7 Schema export, n8n and table counts (step A10)

| Field | Value |
|---|---|
| `users-secrets-schema.sql` CREATE TABLE count | |
| `workflow_entity` exists (yes or no) | |
| `workflow_entity` row count | |
| `credentials_entity` row count | |
| Workflows exported as JSON (file name and size, or "count 0") | |
| Number of tables in `table-counts-<STAMP>.txt` | |

Main tables:

| Table | Rows | Plan value |
|---|---|---|
| `listings` | | 13,132 |
| `listing_snapshots` | | 626,060 |
| `campgrounds` | | 3,652 |
| `events` | | 2,586 |
| `news_items` | | 4,414 |
| `locations` | | 10 |
| `users` | | 2 |
| `api_tokens` | | 2 |
| `secrets` | | not measured |
| `app_settings` | | not measured |

### 1.8 Stop, archive files and removal (steps A11 and A12)

| Check | Result |
|---|---|
| `scout-postgres-1` status and restart policy after step A11 | |
| `n8ndata-<STAMP>.tgz` size and SHA-256 | |
| `live-tree-<STAMP>.tgz` size and SHA-256 | |
| Folders excluded from `live-tree` (and reason) | |
| Scraper image ID | |
| Containers removed: backend, scraper, caddy, n8n, ntfy, cloudflared | |
| Containers of project `scout` after removal | |
| `scraper` container count (must be 0) | |
| Scraper image and Playwright base image gone (yes or no) | |

### 1.9 Encrypted bundle and second device (owner action 0.3, steps A13 and B1)

| Field | Value |
|---|---|
| Bundle file name | |
| Bundle size (bytes) | |
| Bundle SHA-256 | |
| Passphrase saved in the password manager (yes or no) | |
| Decrypt test: dump SHA-256 in the bundle equals `SHA256SUMS` (yes or no) | |
| Second device and folder | |
| `shasum -a 256 -c` on the second device shows `OK` (yes or no) | |
| Optional USB copy (yes or no) | |

Archive of plan 12.1 step 8 (P0-08b uploads the copies to R2 later):

| Archive file | Path on the array | Size | SHA-256 |
|---|---|---|---|
| Old database dump | | | |
| `n8ndata` tar | | | |

### 1.10 DNS (owner action 0.4, Part C)

| Check | Result |
|---|---|
| `before` exports saved on the Mac (both zones) | |
| `after` exports saved on the Mac (both zones) | |
| `after` exports pasted in `dns-2026-11.txt` | |
| Records removed (count, details in `dns-2026-11.txt` section 3) | |
| Home IPv4 count in the `after` exports | |
| Home IPv6 prefix count in the `after` exports | |
| `scout._domainkey` count in the `after` exports | |
| Public DNS answers with the home address | |
| Old web inbox option (route removed or Cloudflare Access) | |
| `mail.iamjason.net` from mobile data | |
| `workers.dev` address of `scout-mail` from mobile data | |
| Mac `curl` result for `mail.iamjason.net` | |

### 1.11 Old mail in D1 (mail M0, Part D)

| Field | Value |
|---|---|
| Owner wants the old mail (yes or no) | |
| Time of the export | |
| D1 tables (names only) | |
| D1 `messages` row count | |
| SQL export file name and size | |
| `.eml` file count | |
| Truncated messages (1,000,000 characters) | |
| Messages rebuilt from fields (no raw message) | |
| Location of the `.eml` files (not in git) | |

### 1.12 Account checks (owner actions 0.5, 0.6 and 0.8, Part E)

Owner action 0.5, Claude Console organization:

| Item | Done (yes or no) | Date |
|---|---|---|
| Stored card removed, or none | | |
| Purchased balance 0 and auto-reload off | | |
| New organization made (only if needed) | | |
| Old API key "anthropic" revoked | | |
| Organization linked at claude.ai Settings > Billing | | |

Owner action 0.6, Claude accounts:

| Account | Usage credits off | Model training off | Date |
|---|---|---|---|
| Owner | | | |
| Wife | | | |

Owner action 0.8, reputation of the home IP address (do not write the address):

| Site | Date | Result | Score or category | Reports | Last report |
|---|---|---|---|---|---|
| Akamai Client Reputation | | | | n/a | n/a |
| Spamhaus | | | | n/a | n/a |
| AbuseIPDB | | | | | |

### 1.13 Live web files compared with git (plan 12.1 step 6, Part F)

| File in `archive/v1/live-web-diff/` | Lines |
|---|---|
| `files-live-vs-git.txt` | |
| `web-live-vs-git.diff` | |
| `files-backend-container-vs-git.txt` | |
| `files-scraper-container-vs-git.txt` | |

- Main difference (one sentence):
- Secret lines removed from these files (count):

### 1.14 P0-01 acceptance summary

| # | Acceptance check (PLAN 13.2, row P0-01) | Evidence in this file | Result |
|---|---|---|---|
| 1 | Dump verified with `pg_restore --list` | 1.6 | |
| 2 | Dump copy on a second device | 1.9 | |
| 3 | `secret.key` copied, SHA-256 recorded | 1.4 | |
| 4 | Autostart off for 7 old containers | 1.3 | |
| 5 | Old compose file renamed | 1.3 | |
| 6 | Scraper container and image gone | 1.8 | |
| 7 | `workflow_entity` count recorded | 1.7 | |
| 8 | Zone exports saved | 1.10, `dns-2026-11.txt` | |
| 9 | No home-IP DNS record | 1.10 | |
| 10 | No `scout._domainkey` | 1.10 | |
| 11 | Old web inbox gives no sign-in page from the internet | 1.10 | |
| 12 | Reputation checks of owner action 0.8 recorded | 1.12 | |

Extra checks from plan 12.1 (not in the acceptance list):

| Check | Evidence | Result |
|---|---|---|
| Restore test count equals the live count | 1.6 | |
| Old D1 mail exported, or "not wanted" recorded (M0) | 1.11 | |
| Live web diff saved | 1.13 | |
| Owner actions 0.5 and 0.6 done | 1.12 | |

### 1.15 Notes and deviations

Write each deviation from the runbook here, with the reason.

-

### Appendix A. Table counts (`table-counts-<STAMP>.txt`)

Paste the file here. It holds table names and numbers only.

```text

```

---

## Part 2. P0-08b: live deploy and first backup

The P0-08b runbook `scout/ops/runbooks/deploy.md` fills this part.
