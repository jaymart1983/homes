# Runbook: listing details and the first-load import (work package L9)

This runbook is for the owner. The lead agent does not contact the server.

The detail job `listings.details` (connector `realtyapi-redfin-detail`) requests one detail response for each
new listing. Code: `scout/scout/connectors/realtyapi_redfin_detail.py`. The import of the stored responses:
`scout/scout/connectors/realtyapi_redfin_detail_import.py`.

## 1. Guards of the detail job

The detail job sends no request in each of these cases. It logs the reason. The listings stay queued.

| Case | Log text (part) | What to do |
|---|---|---|
| The first-load import has not run | `the stored detail responses of the first load are not imported` | Do section 2. |
| Another run of `realtyapi-redfin` is active | `has not finished` or `holds the provider lock` | Nothing. The next hourly run continues. |
| The setting `listings.detail_filter` is not valid | `is not valid` | Correct the setting. |
| The daily limit or the monthly room is used | `0 queued listings planned` | Nothing. The queue continues the next day. |

Other rules:

- The monthly room keeps the credits of the daily search runs of the rest of the billing period.
  Thus a long detail queue never stops the daily refresh.
- One run requests 200 details by default and 1,000 at most (parameter `max_details`).
  The run stops the queue after 75 percent of its 2-hour time limit and keeps the details that it received.
- A detail that the database cannot write sets `detail_state = 'error'` for that listing only.
  The other details of the run stay. A listing with `error` gets no new request.
- When a search run holds a listing row, the detail run does not wait. The listing stays queued with its
  raw record stored. A later run writes the stored detail with 0 requests.

## 2. First-load import (do this once, before you turn on `listings.details`)

Owner decision "First pull" (2026-11-14): the first pull stored a detail response for about 9,441 listings in
`.realtyapi-samples/live-2026-11-14/detail/` (one file `<propertyId>.json.gz` for each listing). A copy is in
`backups/realtyapi-pull-2026-11-14.tgz`. The import writes these responses and sends 0 requests.
Until an import run ends `ok` with one record or more, the detail job sends no request.

Do these steps in this order:

1. Make sure that the newest `ops.backup_log` row is less than 24 hours old.
2. Run the first refresh first (`scout/ops/runbooks/listing-jobs.md`, section 3). Then the listings exist,
   and the import writes each detail at once.
   If you import before the first refresh, the import stores the responses only. The detail job then writes
   500 stored responses in each hourly run, with 0 requests.
3. Copy the folder `detail/` from your Mac to the server share
   `/mnt/user/appdata/scout/import/detail-2026-11-14/`. Do not copy it into git.
4. Run the import in a one-time worker container. The folder is mounted read-only.

```sh
cd /mnt/user/appdata/scout/ops
./dc.sh run --rm -T -v /mnt/user/appdata/scout/import/detail-2026-11-14:/import:ro \
  worker python -m scout.connectors.realtyapi_redfin_detail_import /import
```

5. Read the last log line. It must say `The detail import ended ok` and `Requests: 0`.
   The line before it gives the counts: stored, written to a listing, with no listing yet, bad files.
6. Check the import run and the counts:

```sh
./dc.sh exec -T db psql -X -U scout -d scoutguide -c \
  "select r.id, r.kind, r.outcome, r.requests_made, r.records_seen, r.rows_created, r.rejects, r.error
     from jobs.run r join core.source s on s.id = r.source_id
    where s.slug = 'realtyapi-redfin-detail' order by r.id desc limit 5"
./dc.sh exec -T db psql -X -U scout -d scoutguide -c \
  "select detail_state, count(*) from core.listing group by 1 order by 1"
```

   The import row has kind `import`, outcome `ok` and `requests_made = 0`.
7. Turn on `listings.details` (`scout/ops/runbooks/listing-jobs.md`, section 3).

You can run the import again. It skips each response that is already stored.
If the import ends with an error, nothing is written. Read the error, correct it, and run the import again.

## 3. Turn off the import guard (only with no stored responses)

Do this only on a new install that has no stored detail responses. Then the detail job pays for each detail.

```sh
./dc.sh exec -T db psql -X -U scout -d scoutguide -c \
  "insert into ops.setting (key, value, updated_by) values ('listings.detail_import_required', 'false', 'owner')
   on conflict (key) do update set value = 'false', updated_at = now(), updated_by = 'owner'"
```

To turn the guard on again, delete the row. An import run that ended `ok` also turns off the guard.

## 4. Find the listings with a detail error

```sh
./dc.sh exec -T db psql -X -U scout -d scoutguide -c \
  "select r.parse_error, count(*) from raw.record r join core.source s on s.id = r.source_id
    where s.slug = 'realtyapi-redfin-detail' and r.is_current and r.parse_status <> 'ok' group by 1"
```

`listing_missing` means that the listing does not exist yet. It is not an error.
To request a detail again for a listing with `error`, set its `detail_state` to `none`.
The next refresh queues it, and the next detail run pays 1 credit for it.
