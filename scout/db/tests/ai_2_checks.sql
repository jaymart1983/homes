-- Database checks of work package AI-2 (subsystem-area-intel.md section 11, row AI-2).
-- scout/ops/ci/migrations.sh runs each file in scout/db/tests/ after the last migration and the seeds,
-- as the superuser. Each check raises an error on a failure. The file rolls back each test change at the end.
\set ON_ERROR_STOP on
BEGIN;

DO $$
DECLARE
  n int;
  bad text;
BEGIN
  -- 1. The seed loads 51 layers. Each layer is off and has no confirmed field list.
  SELECT count(*) INTO n FROM core.gis_layer WHERE design_ref IS NOT NULL;
  IF n <> 51 THEN
    RAISE EXCEPTION 'Check failed: the seed gives % catalog layers, not 51.', n;
  END IF;
  SELECT string_agg(key, ', ') INTO bad FROM core.gis_layer
   WHERE design_ref IS NOT NULL AND (state <> 'off' OR fields_checked_at IS NOT NULL);
  IF bad IS NOT NULL THEN
    RAISE EXCEPTION 'Check failed: these layers are not off before the metadata check: %', bad;
  END IF;

  -- 2. Each URL ends with a numeric layer id. No field is a personal field. Only slc_parcels has {*}.
  SELECT string_agg(key, ', ') INTO bad FROM core.gis_layer
   WHERE design_ref IS NOT NULL AND url !~ '/(MapServer|FeatureServer)/[0-9]+$';
  IF bad IS NOT NULL THEN
    RAISE EXCEPTION 'Check failed: these layer URLs do not end with a layer id: %', bad;
  END IF;
  SELECT string_agg(key, ', ') INTO bad FROM core.gis_layer
   WHERE array_to_string(out_fields, ' ') ~* 'owner|own_|care_|applicant|contact|phone|e_?mail|mgr';
  IF bad IS NOT NULL THEN
    RAISE EXCEPTION 'Check failed: these layers request a personal field: %', bad;
  END IF;
  SELECT string_agg(key, ', ') INTO bad FROM core.gis_layer
   WHERE '*' = ANY (out_fields) AND (key <> 'slc_parcels' OR cardinality(strip_fields) = 0);
  IF bad IS NOT NULL THEN
    RAISE EXCEPTION 'Check failed: these layers use the wildcard field list: %', bad;
  END IF;

  -- 3. The planned states and the special rows of the acceptance check.
  SELECT string_agg(key, ', ' ORDER BY key) INTO bad FROM core.gis_layer WHERE planned_state = 'stale';
  IF bad IS DISTINCT FROM 'mag_roadway, slc_bldg_permits, slc_petitions' THEN
    RAISE EXCEPTION 'Check failed: the stale layers are %, not mag_roadway, slc_bldg_permits, slc_petitions.', bad;
  END IF;
  SELECT count(*) INTO n FROM core.gis_layer WHERE key LIKE 'itd\_itip%';
  IF n <> 4 THEN
    RAISE EXCEPTION 'Check failed: itd_itip has % rows, not 4.', n;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM core.gis_layer
                  WHERE key = 'udot_projects' AND deny_ids @> '{18818,18819}' AND group_field = 'pin') THEN
    RAISE EXCEPTION 'Check failed: udot_projects has not the deny pins 18818 and 18819.';
  END IF;

  -- 4. Each provider of a layer exists and is off after install. Each source exists.
  SELECT string_agg(DISTINCT g.provider_key, ', ') INTO bad
    FROM core.gis_layer g JOIN jobs.provider p ON p.key = g.provider_key
   WHERE g.design_ref IS NOT NULL AND (p.enabled OR p.egress_class <> 'open_data');
  IF bad IS NOT NULL THEN
    RAISE EXCEPTION 'Check failed: these providers are on or not open_data after install: %', bad;
  END IF;
  SELECT string_agg(key, ', ') INTO bad FROM core.gis_layer
   WHERE design_ref IS NOT NULL AND (source_slug IS NULL OR geometry_type IS NULL);
  IF bad IS NOT NULL THEN
    RAISE EXCEPTION 'Check failed: these layers have no source or no geometry type: %', bad;
  END IF;
END $$;

-- 5. A layer cannot become active or stale with no confirmed check.
DO $$
BEGIN
  BEGIN
    UPDATE core.gis_layer SET state = 'active' WHERE key = 'udot_projects';
  EXCEPTION WHEN check_violation THEN
    RETURN;
  END;
  RAISE EXCEPTION 'Check failed: a layer became active with no metadata check.';
END $$;

-- 6. A checked layer goes off again when its field list changes (trigger gis_layer_reset_check).
UPDATE core.gis_layer SET fields_checked_at = now(), state = planned_state WHERE key = 'boise_flu';
UPDATE core.gis_layer SET out_fields = array_append(out_fields, 'Shape__Area') WHERE key = 'boise_flu';
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM core.gis_layer
              WHERE key = 'boise_flu' AND (state <> 'off' OR fields_checked_at IS NOT NULL)) THEN
    RAISE EXCEPTION 'Check failed: a field list change did not set the layer off.';
  END IF;
END $$;

ROLLBACK;

\echo AI-2 database checks passed.
