# Runbook: load the GIS layer catalog and run the metadata check (work package AI-2)

The owner runs these steps on the Unraid host. An agent never runs them.

Background (`docs/rebuild/design/subsystem-area-intel.md` sections 5, 6.1 and 8.1):

- `core.gis_layer` holds one row for each government GIS layer that the area report can query (51 layers).
- The seed loads each layer with state `off`. A layer becomes `active` (or `stale`) only after one metadata
  request confirmed each field of the layer. The database refuses an active layer with no confirmed check
  (constraint `gis_layer_checked_before_use`).
- The check sends one request for each layer: `GET <layer url>?f=json`. It goes through `scout.egress`, so the
  allowlist, the path prefixes, the 2 s gap for each host, the daily limit and the ledger apply.
- The check sends 51 requests to 11 government hosts in total. The largest host load is
  `services1.arcgis.com` with 13 requests (about 26 s at the 2 s gap). No request goes to a listing portal.
- An AI-2 research check on 2026-11-14 read the same metadata one time. Each layer matched it.

## 1. Before you start

1. You deployed a release that has the migrations `0350_ai_2_gis_layer_check.sql` and
   `0360_pc_4_parcel_providers.sql`. Check:

   ```sh
   cd /mnt/user/appdata/scout/ops
   q() { ./dc.sh exec -T db psql -X -At -U scout -d scoutguide -c "$1"; }
   q "select string_agg(version, ',' order by version) from public.schema_migrations where version in ('0350', '0360')"
   ```

   The result must be `0350,0360`.
2. The worker runs (`worker.md`).

The examples use the superuser `scout`. Use the name in `SCOUT_DB_SUPERUSER` if it is different.

## 2. Load the seed

1. On the Mac, copy the seed file of the deployed release to the server:
   `scp scout/db/seeds/gis_layers.sql root@<unraid address>:/mnt/user/appdata/scout/seeds/gis_layers.sql`.
2. On the server, load the seed:

   ```sh
   ./dc.sh exec -T db psql -X -q -U scout -d scoutguide -v ON_ERROR_STOP=1 \
     < /mnt/user/appdata/scout/seeds/gis_layers.sql
   ```

   The seed is idempotent. You can load it again. It keeps a state that you set. It does not delete a row.
3. Check: `q "select state, count(*) from core.gis_layer group by 1"`. The result must be `off|51`.

## 3. Turn on the providers of the catalog

The check needs the global pause off (`worker.md` section 6) and these 11 providers on:

```sh
P="'slco-gis','slc-gis','arcgis-services','arcgis-services1','arcgis-services2','arcgis-services5','arcgis-services9','southjordan-gis','achd-gis','itd-gis','compass-gis'"
q "select key, enabled, min_gap_ms, daily_request_budget from jobs.provider where key in ($P) order by key"
q "update jobs.provider set enabled = true, updated_at = now() where key in ($P)"
```

Do not change `min_gap_ms`. It must stay 2000.

## 4. Run the check

1. Show the layers that need a check. This command sends no request:

   ```sh
   ./dc.sh exec -T worker python -m scout.records.gis_layer_check --list
   ```

   The last line must be `51 layers need a check. No request was sent.`
2. Run the check:

   ```sh
   ./dc.sh exec -T worker python -m scout.records.gis_layer_check
   ```

   The command prints one line for each layer: key, result (`passed`, `failed` or `not_checked`) and a note.
   The last line is `Run <id>: 51 passed, 0 failed, 0 not checked.` The exit code is 0 only when each layer passed.
3. Check the states:

   ```sh
   q "select state, count(*) from core.gis_layer group by 1 order by 1"
   ```

   Expected result: `active|48` and `stale|3` (`slc_petitions`, `slc_bldg_permits`, `mag_roadway`).
4. Check the requests: `q "select provider_key, outcome, count(*) from jobs.request_log where run_id = <id> group by 1, 2"`.
   Each row must have the outcome `ok`. The sum must be 51.
5. Write the run id, the time and the result in `docs/rebuild/phase-3-report.md`.

## 5. A layer that did not pass

Read the note: `q "select key, fields_check_note from core.gis_layer where state = 'off'"`.

- `not_checked` (provider off, block, network error, HTTP 5xx): fix the cause. Run step 4.2 again. The check sends
  requests only for the layers with no confirmed field list.
- `failed` with "does not have the fields ...": the agency changed the layer. Tell the lead agent. An agent changes
  `scout/data/gis_layers.yaml`, makes a new seed and a new release. Then do steps 2 and 4 again.
- `failed` with "The egress allowlist refused the URL": the provider row has no matching host or path prefix.
  Tell the lead agent.
- An HTTP 403 or 429 pauses the provider (block rule). Do not retry on the same day. Follow `subsystem-area-intel.md`
  section 8.4.

## 6. Later checks

- `python -m scout.records.gis_layer_check --recheck` checks each layer again (51 requests).
  `--key <layer key>` checks one layer. Repeat `--key` for more layers.
- A change of the URL or of a field list (seed or explorer) sets the layer `off` again. Run the check after the change.
- To stop one layer: `q "update core.gis_layer set state = 'off', state_note = '<reason>' where key = '<key>'"`.
  A new seed load keeps that state.
  A passed check with `--recheck` keeps that state too. To start the layer again, set `state` to `active` or `stale` by hand.
