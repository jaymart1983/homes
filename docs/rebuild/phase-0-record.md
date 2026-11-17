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
| `STAMP` used | `20261116` |
| Date and time of the start (local) | 2026-11-16 07:36 |
| Date and time of the end (local) | 2026-11-16 07:37 (A1 to A11). 2026-11-16 10:13 (A12 and A13). Parts B to G not run yet. |
| Unraid version | 7.4.0 |
| `openssl version` on Unraid | OpenSSL 3.5.9 29 Sep 2026 |

Part A ran over SSH from the lead session on the Windows build machine (owner yes in chat, 2026-11-16, steps A1 to A11).

### 1.2 Inventory (step A2)

| Container | Image | Status before the run |
|---|---|---|
| `scout-postgres-1` | `postgis/postgis:16-3.4` | Up (healthy). Unraid had restarted 20 minutes before. |
| `scout-backend-1` | `scout-backend` | Exited (0) 12 days ago |
| `scout-scraper-1` | `scout-scraper` | Exited (0) 12 days ago |
| `scout-caddy-1` | `scout-caddy` | Exited (0) 12 days ago |
| `scout-n8n-1` | `n8nio/n8n:latest` | Exited (0) 12 days ago |
| `scout-ntfy-1` | `binwiederhier/ntfy:latest` | Exited (2) 12 days ago |
| `scout-cloudflared-1` | `cloudflare/cloudflared:latest` | Exited (137) 12 days ago |

- Size of `/mnt/cache/appdata/scout/pgdata`: 287M
- Other large folders in `/mnt/cache/appdata/scout` (more than 500 MB): `.gradle-home` (1.4G, old Android build cache)

### 1.3 Autostart and compose file (owner action 0.1, steps A3 and A4)

| Check | Result |
|---|---|
| Restart policy `no` on all 7 containers (count of lines that end with `no`) | 7 |
| Unraid autostart file had Scout entries (yes or no, action) | no |
| Compose Manager autostart (yes, no or plugin absent, action) | no (plugin present, no project with autostart `true`) |
| User Scripts or `/boot/config/go` start the stack (yes or no, action) | no |
| Old compose file name, new name | `docker-compose.yml` to `docker-compose.yml.v1-disabled-20261116` |
| Old wrapper `dc`, new name | `dc` to `dc.v1-disabled-20261116` (`dc` is a Docker Compose binary, 64 MB) |
| `docker compose -p scout config` in the old folder shows `no configuration file provided` | yes |

### 1.4 Secret key (owner action 0.2, step A5)

| Field | Value |
|---|---|
| Key source (`file` `/app/secret.key`, `env` `SCOUT_SECRET_KEY`, or `none`) | `env` (`docker cp` found no `/app/secret.key`) |
| `SCOUT_SECRET_KEY` set in the container environment (0 or 1) | 1 |
| Size of `secret.key` in bytes | n/a (no file) |
| SHA-256 of the key | `f460249cdc77a138876f12b156420d8158109385435a46d72b7ff4fc672216e5` (value from `.env`) |
| `.env` copied to `work/env.v1` (yes or no) | yes (mode 600) |

### 1.5 Container file copies (step A6)

| Container | Changed paths (`docker diff`) |
|---|---|
| backend | 124 |
| scraper | 6057 |
| caddy | 0 |
| n8n | 980 |
| ntfy | 3 |
| cloudflared | 0 |

- `container-app-<STAMP>.tgz` entry count: 230 (33,318,738 bytes, SHA-256 `257e34e7fa23bce6d07624d0fb297d2b7f879b68245d9d36f1cb01713175b700`)

### 1.6 Database checks and dumps (owner action 0.3, steps A7 to A9)

| Field | Value |
|---|---|
| Image of `scout-postgres-1` | `postgis/postgis:16-3.4` |
| PostgreSQL version | 16.4 |
| PostGIS version | 3.4.3 |
| Database user name (`POSTGRES_USER`) | `scout` |
| Database name (`POSTGRES_DB`) | `scout` |
| Databases in the cluster | `postgres`, `scout` |
| `listings` count in the live database | 13132 |

Dump files in `/mnt/user/backups/scout-v1/work/`:

| File | Size (bytes) | SHA-256 | `pg_restore --list` exit | Entries | TABLE DATA entries |
|---|---|---|---|---|---|
| `scout-20261116.dump` | 14197641 | `a4effd5bf90381a689a656ac4c16c43549fdadd3189b07ae5eee6c086f0069d3` | 0 | 992 | 144 |
| `globals-20261116.sql` | 513 | `b1e39bb6317dc346dfdc2439c96b0c099742e6dbe725b72a23e045dc22b66b6a` | n/a | n/a | n/a |

Restore test (step A9):

| Field | Value |
|---|---|
| `pg_restore` exit code | 0 |
| Error lines other than `already exists` (count and short text) | 0 |
| `listings` | 13132 |
| `listing_snapshots` | 626060 |
| `users` | 2 |
| Test container removed (yes or no) | yes |

### 1.7 Schema export, n8n and table counts (step A10)

| Field | Value |
|---|---|
| `users-secrets-schema.sql` CREATE TABLE count | 2 |
| `workflow_entity` exists (yes or no) | yes |
| `workflow_entity` row count | 0 |
| `credentials_entity` row count | 0 |
| Workflows exported as JSON (file name and size, or "count 0") | count 0 |
| Number of tables in `table-counts-<STAMP>.txt` | 174 (138 `public`, 34 `tiger`, 2 `topology`) |

Main tables:

| Table | Rows | Plan value |
|---|---|---|
| `listings` | 13132 | 13,132 |
| `listing_snapshots` | 626060 | 626,060 |
| `campgrounds` | 3652 | 3,652 |
| `events` | 2586 | 2,586 |
| `news_items` | 4414 | 4,414 |
| `locations` | 10 | 10 |
| `users` | 2 | 2 |
| `api_tokens` | 2 | 2 |
| `secrets` | 9 | not measured |
| `app_settings` | 5 | not measured |

### 1.8 Stop, archive files and removal (steps A11 and A12)

| Check | Result |
|---|---|
| `scout-postgres-1` status and restart policy after step A11 | `exited no` |
| `n8ndata-<STAMP>.tgz` size and SHA-256 | 451 bytes, 10 entries, `c652df359b769dd8736636c2803adb230f3e163eefae555226bb02378af54eb3` |
| `live-tree-<STAMP>.tgz` size and SHA-256 | 97,163,633 bytes, 1,331 entries, `b8cef42f63e7fe24b41f055b2d9153e91f0896a55ce930035a447fd39b71dd4b` |
| Folders excluded from `live-tree` (and reason) | `pgdata`, `n8ndata`, `ntfydata`, `.env*` (runbook), `.gradle-home` (1.4G build cache, no app files) |
| Scraper image ID | `sha256:ced4e6872af0b50090918c9c3bc8462d0366d1609caf5ef31e5a0b167b720e7b` (`scout-scraper:latest`) |
| Containers removed: backend, scraper, caddy, n8n, ntfy, cloudflared | yes, all 6 (owner yes, 2026-11-16) |
| Containers of project `scout` after removal | `scout-postgres-1` only |
| `scraper` container count (must be 0) | 0 |
| Scraper image and Playwright base image gone (yes or no) | yes. Scraper image deleted. The Playwright base image was not on the server. 0 images match `scraper` or `playwright`. |

### 1.9 Encrypted bundle and second device (owner action 0.3, steps A13 and B1)

| Field | Value |
|---|---|
| Bundle file name | `/mnt/user/backups/scout-v1/scout-v1-protect-20261116.tar.enc` (256 tar entries) |
| Bundle size (bytes) | 182,210,592 |
| Bundle SHA-256 | `69437728fc456016510014d36dae143f93d5c273bd2922dff78b667de2250834` |
| Passphrase saved in the password manager (yes or no) | yes. Bitwarden folder `AiAutomation`, item `SCOUT_BACKUP_PASSPHRASE` |
| Decrypt test: dump SHA-256 in the bundle equals `SHA256SUMS` (yes or no) | yes (`a4effd5b...0069d3`) |
| Second device and folder | |
| `shasum -a 256 -c` on the second device shows `OK` (yes or no) | |
| Optional USB copy (yes or no) | |

Archive of plan 12.1 step 8 (P0-08b uploads the copies to R2 later):

| Archive file | Path on the array | Size | SHA-256 |
|---|---|---|---|
| Old database dump | `/mnt/user/backups/scout-v1/work/scout-20261116.dump` | 14,197,641 | `a4effd5bf90381a689a656ac4c16c43549fdadd3189b07ae5eee6c086f0069d3` |
| `n8ndata` tar | `/mnt/user/backups/scout-v1/work/n8ndata-20261116.tgz` | 451 | `c652df359b769dd8736636c2803adb230f3e163eefae555226bb02378af54eb3` |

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
| 1 | Dump verified with `pg_restore --list` | 1.6 | pass |
| 2 | Dump copy on a second device | 1.9 | |
| 3 | `secret.key` copied, SHA-256 recorded | 1.4 | pass (key source `env`, copied in `env.v1`) |
| 4 | Autostart off for 7 old containers | 1.3 | pass |
| 5 | Old compose file renamed | 1.3 | pass |
| 6 | Scraper container and image gone | 1.8 | pass |
| 7 | `workflow_entity` count recorded | 1.7 | pass (0 rows) |
| 8 | Zone exports saved | 1.10, `dns-2026-11.txt` | |
| 9 | No home-IP DNS record | 1.10 | |
| 10 | No `scout._domainkey` | 1.10 | |
| 11 | Old web inbox gives no sign-in page from the internet | 1.10 | |
| 12 | Reputation checks of owner action 0.8 recorded | 1.12 | |

Extra checks from plan 12.1 (not in the acceptance list):

| Check | Evidence | Result |
|---|---|---|
| Restore test count equals the live count | 1.6 | pass |
| Old D1 mail exported, or "not wanted" recorded (M0) | 1.11 | |
| Live web diff saved | 1.13 | |
| Owner actions 0.5 and 0.6 done | 1.12 | |

### 1.15 Notes and deviations

Write each deviation from the runbook here, with the reason.

- A13: the lead ran the step over SSH (owner yes, 2026-11-16). `openssl` read the passphrase from the environment (`-pass env:`), not from the keyboard. The passphrase came from Bitwarden in RAM. It was not printed or written to a file.
- A13: `SHA256SUMS` has no `secret.key` line. The v1 key source is `env`, so the key is in `env.v1`.
- A12: the Playwright base image `mcr.microsoft.com/playwright/python:v1.49.0-noble` was not on the server. `docker rmi` gave "No such image".

### Appendix A. Table counts (`table-counts-<STAMP>.txt`)

Paste the file here. It holds table names and numbers only.

```text
public|agent_checkpoints|0
public|agent_execution|0
public|agent_execution_threads|0
public|agent_files|0
public|agent_history|0
public|agent_task_definition|0
public|agent_task_run_lock|0
public|agent_task_snapshot|0
public|agents|0
public|agents_memory_entries|0
public|agents_memory_entry_cursors|0
public|agents_memory_entry_locks|0
public|agents_memory_entry_sources|0
public|agents_messages|0
public|agents_observation_cursors|0
public|agents_observation_locks|0
public|agents_observations|0
public|agents_resources|0
public|agents_threads|0
public|ai_builder_temporary_workflow|0
public|annotation_tag_entity|0
public|api_tokens|2
public|app_settings|5
public|auth_identity|0
public|auth_provider_sync_history|0
public|availability_changes|4
public|availability_snapshots|2665
public|binary_data|0
public|campground_watches|1
public|campgrounds|3652
public|chat_hub_agent_tools|0
public|chat_hub_agents|0
public|chat_hub_messages|0
public|chat_hub_session_tools|0
public|chat_hub_sessions|0
public|chat_hub_tools|0
public|collection_records|0
public|collections|0
public|credential_dependency|0
public|credentials_entity|0
public|data_table|0
public|data_table_column|0
public|deployment_key|4
public|dynamic_credential_entry|0
public|dynamic_credential_resolver|0
public|dynamic_credential_user_entry|0
public|evaluation_collection|0
public|evaluation_config|0
public|event_destinations|0
public|event_watches|8
public|events|2586
public|execution_annotation_tags|0
public|execution_annotations|0
public|execution_data|0
public|execution_entity|0
public|execution_metadata|0
public|folder|0
public|folder_tag|0
public|insights_by_period|0
public|insights_metadata|0
public|insights_raw|0
public|installed_nodes|0
public|installed_packages|0
public|instance_ai_checkpoints|0
public|instance_ai_iteration_logs|0
public|instance_ai_mcp_registry_connections|0
public|instance_ai_messages|0
public|instance_ai_observation_cursors|0
public|instance_ai_observation_locks|0
public|instance_ai_observational_memory|0
public|instance_ai_observations|0
public|instance_ai_pending_confirmations|0
public|instance_ai_resources|0
public|instance_ai_run_snapshots|0
public|instance_ai_threads|0
public|instance_ai_workflow_snapshots|0
public|instance_version_history|1
public|invalid_auth_token|0
public|itineraries|15
public|job_runs|1663
public|listing_area_pulls|0
public|listing_snapshots|626060
public|listings|13132
public|locations|10
public|mcp_registry_server|74
public|migrations|205
public|news_items|4414
public|notifications|893
public|oauth_access_tokens|0
public|oauth_authorization_codes|0
public|oauth_clients|0
public|oauth_refresh_tokens|0
public|oauth_user_consents|0
public|pages|0
public|processed_data|0
public|project|1
public|project_relation|1
public|project_secrets_provider_access|0
public|research_events|0
public|research_items|0
public|role|15
public|role_mapping_rule|0
public|role_mapping_rule_project|0
public|role_scope|554
public|roles|3
public|scope|210
public|scrape_jobs|2
public|scrape_queue|243
public|scrapers|0
public|secrets|9
public|secrets_provider_connection|0
public|settings|3
public|shared_credentials|0
public|shared_workflow|0
public|sites|1
public|spatial_ref_sys|8500
public|tag_entity|0
public|test_case_execution|0
public|test_run|0
public|token_exchange_jti|0
public|trusted_key|0
public|trusted_key_source|0
public|us_states|52
public|user|1
public|user_api_keys|3
public|user_favorites|0
public|users|2
public|variables|0
public|webhook_entity|0
public|workflow_builder_session|0
public|workflow_dependency|0
public|workflow_entity|0
public|workflow_history|0
public|workflow_publication_outbox|0
public|workflow_publish_history|0
public|workflow_published_version|0
public|workflow_statistics|0
public|workflows_tags|0
tiger|addr|0
tiger|addrfeat|0
tiger|bg|0
tiger|county|0
tiger|county_lookup|0
tiger|countysub_lookup|0
tiger|cousub|0
tiger|direction_lookup|28
tiger|edges|0
tiger|faces|0
tiger|featnames|0
tiger|geocode_settings|0
tiger|geocode_settings_default|7
tiger|loader_lookuptables|13
tiger|loader_platform|2
tiger|loader_variables|1
tiger|pagc_gaz|835
tiger|pagc_lex|2938
tiger|pagc_rules|4354
tiger|place|0
tiger|place_lookup|0
tiger|secondary_unit_lookup|39
tiger|state|0
tiger|state_lookup|59
tiger|street_type_lookup|609
tiger|tabblock|0
tiger|tabblock20|0
tiger|tract|0
tiger|zcta5|0
tiger|zip_lookup|0
tiger|zip_lookup_all|0
tiger|zip_lookup_base|0
tiger|zip_state|0
tiger|zip_state_loc|0
topology|layer|0
topology|topology|0
```

---

## Part 2. P0-08b: live deploy and first backup

The P0-08b runbook `scout/ops/runbooks/deploy.md` fills this part.
