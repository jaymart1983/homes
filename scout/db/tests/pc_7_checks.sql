-- Database checks of work package PC-7 (subsystem-property-context.md section 10, row PC-7).
-- scout/ops/ci/migrations.sh runs each file in scout/db/tests/ after the last migration and the seeds,
-- as the superuser. Each check raises an error on a failure. The file changes no row.
\set ON_ERROR_STOP on

DO $$
BEGIN
  -- 1. The floodInfo source uses the RealtyAPI provider, so the listing budget applies to each call.
  IF NOT EXISTS (SELECT 1 FROM core.source
                  WHERE slug = 'realtyapi-floodinfo' AND provider_key = 'realtyapi-redfin' AND kind = 'api') THEN
    RAISE EXCEPTION 'Check failed: the source realtyapi-floodinfo with the provider realtyapi-redfin is missing.';
  END IF;
  -- 2. The estimate job has a source with no provider. It sends no request.
  IF NOT EXISTS (SELECT 1 FROM core.source WHERE slug = 'scout-insurance' AND provider_key IS NULL) THEN
    RAISE EXCEPTION 'Check failed: the source scout-insurance with no provider is missing.';
  END IF;
  -- 3. The floodInfo batch is a daily schedule. It is off after install.
  IF NOT EXISTS (SELECT 1 FROM jobs.schedule
                  WHERE kind = 'insurance.floodinfo' AND provider_key = 'realtyapi-redfin'
                    AND run_interval = interval '1 day' AND NOT enabled AND area_id IS NULL) THEN
    RAISE EXCEPTION 'Check failed: the daily schedule insurance.floodinfo (off) is missing.';
  END IF;
  -- 4. The estimate job is a daily schedule with no provider. It is on after install.
  IF NOT EXISTS (SELECT 1 FROM jobs.schedule
                  WHERE kind = 'insurance.estimate' AND provider_key IS NULL
                    AND run_interval = interval '1 day' AND enabled AND area_id IS NULL) THEN
    RAISE EXCEPTION 'Check failed: the daily schedule insurance.estimate (on) is missing.';
  END IF;
  -- 5. The RealtyAPI provider allows each path on its host, so /floodInfo can leave through scout.egress.
  IF NOT EXISTS (SELECT 1 FROM jobs.provider
                  WHERE key = 'realtyapi-redfin' AND 'redfin.realtyapi.io' = ANY (hosts)
                    AND cardinality(path_prefixes) = 0) THEN
    RAISE EXCEPTION 'Check failed: the provider realtyapi-redfin does not allow the path /floodInfo.';
  END IF;
END $$;
