# Runbook: map snapshots for MCP results (work package OPT-SNAP)

This runbook is for the owner. An agent does not run these steps.
Run each command on the Unraid server in the Scout folder, like `scout/ops/runbooks/worker.md`.

The part is optional (PLAN.md sections 7.5 and 13.9). It is off after install. Turn it on only if you want it.

## What the package installs

| Part | State after install | Outbound requests |
|---|---|---|
| Setting `optional.map_snapshots` | `false` | 0 |
| MCP tool `get_map_snapshot` on `/mcp` | Hidden. Each call gets 403 | 0. The tool reads the database and the local PMTiles file |
| Python package `pillow` in the `app` image | Installed | 0 |

Migration: `scout/db/migrations/1070_opt_snap_switch.sql`. It creates no table.

## What the tool does

- An AI app (Claude or Gemini) calls `get_map_snapshot` with a location, with 30 or fewer records, or with both.
- The server draws a PNG map from `/mnt/user/appdata/scout/tiles/ut_id.pmtiles` (owner action 0.16).
- Each record gets a numbered marker. The JSON text lists each marker with its Scout link.
- The image holds map data and markers only. It never holds a listing photo or another picture.
  - The renderer has no image input.
  - The reader refuses a PMTiles file with raster tiles.
- The agent endpoint `/mcp/agent` does not have the tool.

## Before you turn it on

1. Apply the migrations and start the new `app` image as usual (`scout/ops/runbooks/deploy.md`).
2. Make sure that the basemap file exists:

   ```sh
   ls -l /mnt/user/appdata/scout/tiles/ut_id.pmtiles
   ```

   If the file does not exist, the tool answers "The Scout server has no basemap file". Do owner action 0.16 first.

## Turn it on

```sh
./dc.sh exec -T db psql -X -At -U scout -d scoutguide -c \
  "UPDATE ops.setting SET value = 'true', updated_at = now(), updated_by = 'owner' WHERE key = 'optional.map_snapshots';"
```

- Only the JSON value `true` turns the tool on.
- No restart is necessary. The server reads the setting for each MCP request.

## Manual test (not run by an agent)

1. Open Claude with the Scout connector on `https://app.scoutguide.net/mcp`. Start a new chat, so that Claude reads the tool list again.
2. Ask: "Show me a map of Millcreek with the three newest listings."
3. Expected result:
   - Claude calls `get_map_snapshot`. The answer shows a map with roads, water and parks.
   - Each listing has a red marker with a number. The text names each listing with its Scout link.
   - The bottom right corner shows "© OpenStreetMap contributors".
4. Ask for a map of Southeast Boise. The basemap extract must cover Idaho, or the image is gray with markers only.
5. Do the same test in Gemini. Image display in Gemini is not confirmed (PLAN.md section 7.5). The links always work.
6. Check the audit rows:

   ```sh
   ./dc.sh exec -T db psql -X -At -U scout -d scoutguide -c \
     "SELECT at, client_kind, status, error_code, duration_ms FROM ops.mcp_call
       WHERE tool = 'get_map_snapshot' ORDER BY id DESC LIMIT 10;"
   ```

   - `status` is `ok`. `duration_ms` is usually below 3000.
   - If `duration_ms` is frequently above 5000, report the values. The renderer stops after 10 seconds.

## Problems

| Answer or log line | Cause | Action |
|---|---|---|
| HTTP 403, `error_code` `tool_hidden` | The switch is off | Turn it on |
| "The Scout server has no basemap file" (`no_basemap`) | The file `ut_id.pmtiles` is not in the tiles folder | Owner action 0.16 |
| "Scout draws other maps at this time" (`busy`) | Two snapshots were in work | Try again |
| "Scout cannot draw this view" (`snapshot_limit`) | The view is too large, too detailed or too slow | Use a smaller area |
| Log: "The basemap file is not usable for a snapshot" (`internal`) | The file is damaged, has raster tiles or uses Brotli or Zstandard | Replace the file with a Protomaps vector extract (gzip) |

## Turn it off

```sh
./dc.sh exec -T db psql -X -At -U scout -d scoutguide -c \
  "UPDATE ops.setting SET value = 'false', updated_at = now(), updated_by = 'owner' WHERE key = 'optional.map_snapshots';"
```

The tool goes away from the tool list of each new chat. A call gets 403.
