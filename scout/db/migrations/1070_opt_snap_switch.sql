-- migrate:up
-- Work package OPT-SNAP (PLAN.md section 13.9, optional part, and section 7.5 "Map snapshots").
-- The /mcp tool get_map_snapshot draws a small map image from the local PMTiles file.
-- The tool sends no outbound request. The image holds vector map data and markers only.
-- The setting optional.map_snapshots turns the tool on. The value after install is false.
-- With the value false, /mcp does not list the tool and refuses each call of it.
-- This file creates no table. It adds one ops.setting row.
SET LOCAL ROLE scout_owner;

INSERT INTO ops.setting (key, value, updated_by)
VALUES ('optional.map_snapshots', 'false'::jsonb, 'migration:opt-snap')
ON CONFLICT (key) DO NOTHING;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DELETE FROM ops.setting WHERE key = 'optional.map_snapshots';
RESET ROLE;
