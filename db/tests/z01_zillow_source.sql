-- Database checks of work package Z-01 (Zillow as a second listing source, OWNER-DECISIONS.md, Listings).
-- scout/ops/ci/migrations.sh runs each file in scout/db/tests/ after the migrations and the seeds,
-- as the superuser. Each check raises an error on a failure. The file rolls back each test row.
\set ON_ERROR_STOP on
BEGIN;

DO $$
BEGIN
  -- 1. The provider is off after install. Its allowlist has only the Zillow search path of RealtyAPI.
  IF NOT EXISTS (SELECT 1 FROM jobs.provider
                  WHERE key = 'realtyapi-zillow' AND NOT enabled AND egress_class = 'licensed_api'
                    AND hosts = ARRAY['zillow.realtyapi.io'] AND path_prefixes = ARRAY['/search/byaddress']
                    AND daily_credit_limit IS NOT NULL AND monthly_request_limit IS NOT NULL) THEN
    RAISE EXCEPTION 'Check failed: the provider realtyapi-zillow is missing, is on, or has a wrong allowlist.';
  END IF;
  -- 2. The source exists. Redfin stays the main source: Zillow has a worse trust_rank than 50.
  IF NOT EXISTS (SELECT 1 FROM core.source
                  WHERE slug = 'realtyapi-zillow' AND provider_key = 'realtyapi-zillow' AND trust_rank > 50) THEN
    RAISE EXCEPTION 'Check failed: the source realtyapi-zillow is missing or has a wrong trust_rank.';
  END IF;
  -- 3. query_data reads the prices of each source, but not the zpid table.
  IF NOT has_table_privilege('scout_readonly', 'core.listing_source_price', 'SELECT') THEN
    RAISE EXCEPTION 'Check failed: scout_readonly cannot read core.listing_source_price.';
  END IF;
  IF has_table_privilege('scout_readonly', 'core.listing_zillow', 'SELECT') THEN
    RAISE EXCEPTION 'Check failed: scout_readonly can read core.listing_zillow.';
  END IF;
  -- 4. The app reads the Zillow tables but cannot change them.
  IF has_table_privilege('scout_app', 'core.listing_zillow', 'INSERT')
     OR has_table_privilege('scout_app', 'core.listing_source_price', 'UPDATE') THEN
    RAISE EXCEPTION 'Check failed: scout_app can change a Zillow table.';
  END IF;
END $$;

-- 5. A listing_zillow row with no listing needs the method none. A row with a listing has no skip reason.
CREATE FUNCTION pg_temp.z01_expect_error(p_sql text, p_label text) RETURNS void LANGUAGE plpgsql AS $$
BEGIN
  BEGIN
    EXECUTE p_sql;
  EXCEPTION WHEN OTHERS THEN
    RETURN;
  END;
  RAISE EXCEPTION 'Check failed: % (the statement did not fail)', p_label;
END $$;

SELECT pg_temp.z01_expect_error($$INSERT INTO core.listing_zillow (zpid, match_method, subtype, listing_status,
  marketing_status) VALUES ('1', 'address', 'agent', 'forSale', 'active')$$, 'a match method with no listing');
SELECT pg_temp.z01_expect_error($$INSERT INTO core.listing_zillow (zpid, match_method, subtype, listing_status,
  marketing_status) VALUES ('x1', 'none', 'agent', 'forSale', 'active')$$, 'a zpid that is not a number');
SELECT pg_temp.z01_expect_error($$INSERT INTO core.listing_zillow (zpid, match_method, subtype, listing_status,
  marketing_status) VALUES ('2', 'none', 'rental', 'forSale', 'active')$$, 'an unknown subtype');
INSERT INTO core.listing_zillow (zpid, match_method, subtype, listing_status, marketing_status, skip_reason)
VALUES ('3', 'none', 'agent', 'preForeclosure', 'offMarket', 'off_market');

ROLLBACK;
\echo Z-01 database checks passed.
