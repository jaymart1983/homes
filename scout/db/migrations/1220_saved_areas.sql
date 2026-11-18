-- migrate:up
-- Stream S5 Map (docs/rebuild/AIR-PLAN.md section 4, "S5 Map"). Saved Areas of the map.
-- A person saves the current view or a drawn polygon with a name. Both persons see each area.
-- The map dropdown lists the areas. A click fits the map to the area. AiR tools use an area as a scope.
-- This file does these steps:
--   1. It creates core.saved_area.
--   2. It adds the two old quick views "Utah" and "Boise" of lib/map/config.ts (REGIONS) as seed rows.
-- scout_readonly gets no grant here. The integration migration (1290 to 1299) adds it.
SET LOCAL ROLE scout_owner;

CREATE TABLE core.saved_area (
  id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  user_id     int    REFERENCES auth.app_user(id),
  name        text   NOT NULL CHECK (length(btrim(name)) BETWEEN 1 AND 60 AND name = btrim(name)),
  geom        geography(Polygon, 4326) NOT NULL,
  source      text   NOT NULL CHECK (source IN ('bounds', 'drawn', 'seed')),
  sort        int    NOT NULL DEFAULT 0,
  created_at  timestamptz NOT NULL DEFAULT now(),
  updated_at  timestamptz NOT NULL DEFAULT now(),
  deleted_at  timestamptz
);
CREATE UNIQUE INDEX saved_area_name_ux ON core.saved_area (lower(name)) WHERE deleted_at IS NULL;
CREATE INDEX saved_area_geom_gix ON core.saved_area USING gist (geom);
COMMENT ON TABLE core.saved_area IS 'Saved Areas of the map. A person saves a view or a drawn polygon with a name. Both persons see each area. A delete sets deleted_at.';
COMMENT ON COLUMN core.saved_area.id IS 'Saved area id.';
COMMENT ON COLUMN core.saved_area.user_id IS 'Person that saved the area. Null for a seed row.';
COMMENT ON COLUMN core.saved_area.name IS 'Name of the area, 1 to 60 characters, with no space at the start or end. Unique (case-insensitive) among the areas that are not deleted.';
COMMENT ON COLUMN core.saved_area.geom IS 'Area polygon (WGS 84). A saved view is the rectangle of the map bounds.';
COMMENT ON COLUMN core.saved_area.source IS 'Origin of the polygon: bounds (a saved map view), drawn (a polygon that a person drew) or seed (a migration row).';
COMMENT ON COLUMN core.saved_area.sort IS 'Position in the dropdown. A lower value comes first.';
COMMENT ON COLUMN core.saved_area.created_at IS 'Time when the area was saved.';
COMMENT ON COLUMN core.saved_area.updated_at IS 'Time of the last change of the name or the polygon.';
COMMENT ON COLUMN core.saved_area.deleted_at IS 'Time of the delete. Null for an area that shows. The name of a deleted area is free again.';

ALTER TABLE core.saved_area OWNER TO scout_owner;
-- The app reads and writes the areas. A delete is an UPDATE of deleted_at.
GRANT SELECT, INSERT, UPDATE ON core.saved_area TO scout_app;
-- The worker (AiR tools) and the explorer read the areas.
GRANT SELECT ON core.saved_area TO scout_worker, scout_explorer;

-- The old quick views. Each rectangle is the view of a 1280 x 800 pixel map at the old center and zoom.
INSERT INTO core.saved_area (name, geom, source, sort)
VALUES ('Utah', ST_MakeEnvelope(-112.60, 40.28, -111.18, 40.96, 4326)::geography, 'seed', 0),
       ('Boise', ST_MakeEnvelope(-116.68, 43.40, -115.80, 43.80, 4326)::geography, 'seed', 1);

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DROP TABLE IF EXISTS core.saved_area;
RESET ROLE;
