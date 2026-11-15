# Runbook: statewide road events (work package AI-7, optional)

The area report can show live road work and closures from UDOT Traffic (Utah) and 511 Idaho.
This part is optional. It is off after install. Without the keys, the report has no live state closures.

- Code: `scout/scout/connectors/traffic511.py`, `udot_events.py`, `idaho511.py`.
- Rows: migration `scout/db/migrations/1040_ai_7_event_cache.sql`.
- Providers: `udot-traffic` (host `www.udottraffic.utah.gov`) and `idaho-511` (host `511.idaho.gov`).
- Limits in code and rows: one request each 6 s or more for each host, 50 requests each day, cache 15 minutes.
  The worker reads a feed only when a report needs it. There is no regular poll.

## 1. Get the keys (owner action 3)

1. Create a free developer account at https://www.udottraffic.utah.gov/developers/doc.
2. Create a free developer account at https://511.idaho.gov/developers/doc.
3. Read the terms of use of each service. Stop if a term forbids a personal app that stores events for 30 days.
4. Request a developer key in each account. Claude does not create these accounts.

## 2. Store the keys on the server

Do these steps on the Unraid server. Do not put a key in an env file, a chat or a commit.

```sh
SECD=/mnt/user/appdata/scout/secrets
install -m 400 /dev/null "$SECD/udot_traffic_key"
install -m 400 /dev/null "$SECD/idaho511_key"
# Open each file with an editor and paste the key on one line. Save the file.
```

An empty file keeps the feed off. The worker reads the file before each refresh. A new key works without a restart.

## 3. Give the files to the worker container

`scout/ops/compose.yml` does not mount these files yet. Ask the lead agent to add these lines, or add them yourself:

```yaml
services:
  worker:
    secrets:
      - realtyapi_key
      - anthropic_key
      - udot_traffic_key
      - idaho511_key

secrets:
  udot_traffic_key:
    file: ${SCOUT_SECRETS_DIR:-/mnt/user/appdata/scout/secrets}/udot_traffic_key
  idaho511_key:
    file: ${SCOUT_SECRETS_DIR:-/mnt/user/appdata/scout/secrets}/idaho511_key
```

Docker Compose stops when a secret file does not exist. Do step 2 before this step. Then deploy with `scout/ops/deploy.sh`.

## 4. Turn the providers on

Use the Jobs page, or run this SQL as `scout_owner`:

```sql
UPDATE jobs.provider SET enabled = true, updated_at = now() WHERE key IN ('udot-traffic', 'idaho-511');
```

## 5. Check the result

Status on 2026-11-15: the area report does not use the feed yet. The report job
(`scout/scout/jobs/area_report.py`, work package AI-4) has no handler for the query mode `statewide_cache`.
Each report thus shows the layers `udot_events` and `idaho511_events` with the outcome `off` and the text
"No handler is installed for this layer and the requested parts." No request goes to the two hosts.
Sections 1 to 4 of this runbook are safe to do now, but they have no effect on a report.
Do the check below only after the lead agent adds the handler. The handler must do these steps:

- Call `udot_cache(...).ensure_fresh()` or `idaho_cache(...).ensure_fresh()`.
- Write `CacheResult.report_outcome` to `core.listing_report_layer.outcome`.
- Link the rows of `events_near()` with `core.listing_item_link`.

The check:

1. Request one area report for a Salt Lake City listing.
2. Run this SQL:

```sql
SELECT at, host, outcome, status_code FROM jobs.request_log
 WHERE provider_key IN ('udot-traffic', 'idaho-511') ORDER BY at DESC LIMIT 5;
SELECT key, last_ok_at, last_error_at, fail_streak FROM core.gis_layer
 WHERE key IN ('udot_events', 'idaho511_events');
```

3. Expected: one row with outcome `ok` and status 200. `last_ok_at` is set. A second report within 15 minutes adds no row.
4. If the status is 401, the key is not valid. Check the key file.
   A `jobs.run` row with the outcome `error` and an error text such as `EgressUnavailable` or `PoolTimeout`
   shows a failure in the worker. The text is the type name of the error only.
5. If the status is 403 or 429, the worker pauses the provider. After 3 blocks in sequence, it disables the provider
   and sends a notice. Do not turn it on again before you know the cause.

## 6. Turn the feature off

```sql
UPDATE jobs.provider SET enabled = false, updated_at = now() WHERE key IN ('udot-traffic', 'idaho-511');
```

You can also empty the key files. The cached rows stay. Each refresh deletes the rows that no pull saw for 30 days
and that no report links. With the feature off, no refresh runs. To remove the rows, run this SQL as `scout_owner`:

```sql
DELETE FROM core.activity_item a
 WHERE a.layer_key IN ('udot_events', 'idaho511_events')
   AND NOT EXISTS (SELECT 1 FROM core.listing_item_link k WHERE k.activity_item_id = a.id);
```
