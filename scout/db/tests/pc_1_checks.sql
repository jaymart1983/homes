-- Database checks of work package PC-1 (subsystem-property-context.md section 10, row PC-1).
-- scout/ops/ci/migrations.sh runs each file in scout/db/tests/ after the last migration and the seeds,
-- as the superuser. Each check raises an error on a failure. The file rolls back each test row at the end.
\set ON_ERROR_STOP on
BEGIN;

CREATE FUNCTION pg_temp.pc1_expect_error(p_sql text, p_label text) RETURNS void LANGUAGE plpgsql AS $$
BEGIN
  BEGIN
    EXECUTE p_sql;
  EXCEPTION WHEN OTHERS THEN
    RETURN;
  END;
  RAISE EXCEPTION 'Check failed: % (the statement did not fail)', p_label;
END $$;

-- 1. The schema ref and the PC-1 tables exist.
DO $$
DECLARE
  t text;
BEGIN
  IF to_regnamespace('ref') IS NULL THEN
    RAISE EXCEPTION 'Check failed: the schema ref does not exist.';
  END IF;
  FOREACH t IN ARRAY ARRAY['ref.tax_rate', 'ref.tax_rule', 'ref.insurance_param', 'ref.insurance_band',
                           'ref.flood_policy_cost', 'core.parcel', 'core.tax_history', 'core.listing_context',
                           'core.insurance_estimate', 'core.insurance_quote'] LOOP
    IF to_regclass(t) IS NULL THEN
      RAISE EXCEPTION 'Check failed: the table % does not exist.', t;
    END IF;
  END LOOP;
END $$;

-- 2. The seed has each NAIC Table 4 HO-3 band for UT and ID, with the table page on each row.
DO $$
DECLARE
  n int;
BEGIN
  SELECT count(*) INTO n FROM ref.insurance_band WHERE version = '2026.1' AND policy_form = 'HO-3';
  IF n <> 30 THEN
    RAISE EXCEPTION 'Check failed: ref.insurance_band has % rows for 2026.1, not 30.', n;
  END IF;
  SELECT count(*) INTO n FROM ref.insurance_band
   WHERE version = '2026.1' AND (band_low_usd < 250000 OR band_low_usd IN (275000, 325000)) AND NOT in_research;
  IF n <> 12 THEN
    RAISE EXCEPTION 'Check failed: % added bands, not 12 (6 for each state).', n;
  END IF;
  IF EXISTS (SELECT 1 FROM ref.insurance_band
              WHERE (state, source_page_printed, source_page_pdf) NOT IN (('UT', 121, 124), ('ID', 57, 60))) THEN
    RAISE EXCEPTION 'Check failed: a band row has the wrong table page.';
  END IF;
  -- Values of research/home-insurance.md 5.1 and the anchors of design 6.3.
  IF NOT EXISTS (SELECT 1 FROM ref.insurance_band WHERE state = 'UT' AND band_low_usd = 450000
                    AND band_high_usd = 499999 AND avg_premium_usd = 1055 AND anchor_usd = 475000)
     OR NOT EXISTS (SELECT 1 FROM ref.insurance_band WHERE state = 'ID' AND band_low_usd = 1000000
                    AND band_high_usd IS NULL AND avg_premium_usd = 3074 AND anchor_usd = 1250000)
     OR NOT EXISTS (SELECT 1 FROM ref.insurance_band WHERE state = 'UT' AND band_low_usd = 275000
                    AND avg_premium_usd = 871 AND anchor_usd = 287500 AND NOT in_research) THEN
    RAISE EXCEPTION 'Check failed: a known band value is not in ref.insurance_band.';
  END IF;
END $$;

-- 3. The Taylorsville values of design 6.2, the flood quartiles and the tax rules are in the seed.
DO $$
DECLARE
  n int;
BEGIN
  SELECT count(*) INTO n FROM ref.insurance_param
   WHERE version = '2026.1' AND (key, value) IN (
     ('ut_taylorsville_brick_p25', 939), ('ut_taylorsville_brick_median', 1382),
     ('ut_taylorsville_brick_p75', 3057), ('ut_taylorsville_frame_p25', 956),
     ('ut_taylorsville_frame_median', 1488), ('ut_taylorsville_frame_p75', 2652));
  IF n <> 6 THEN
    RAISE EXCEPTION 'Check failed: % of 6 Taylorsville values are in ref.insurance_param.', n;
  END IF;
  SELECT count(*) INTO n FROM ref.flood_policy_cost WHERE version = '2026.1';
  IF n <> 6 THEN
    RAISE EXCEPTION 'Check failed: ref.flood_policy_cost has % rows, not 6.', n;
  END IF;
  -- PC-11 verified the ID rule on 2026-11-15. The seed sets verified = true on that row.
  IF NOT EXISTS (SELECT 1 FROM ref.tax_rule WHERE state = 'UT' AND year = 2026 AND residential_taxable_share = 0.55)
     OR NOT EXISTS (SELECT 1 FROM ref.tax_rule WHERE state = 'ID' AND year = 2026 AND exemption_percent = 0.50
                    AND exemption_cap = 125000 AND verified) THEN
    RAISE EXCEPTION 'Check failed: the tax rules are not in ref.tax_rule.';
  END IF;
END $$;

-- 4. Test rows.
INSERT INTO core.listing (address_line, address_key, geom, status, list_price, source_id, created_by, updated_by)
VALUES ('1 pc1 test st', '1 pc1 test st|84106', 'SRID=4326;POINT(-111.86 40.72)', 'active', 430000,
        (SELECT id FROM core.source WHERE slug = 'legacy-redfin'), 'migration:legacy', 'migration:legacy');

INSERT INTO core.parcel (county_fips, apn_raw, apn_norm, tax_year, market_value, taxable_value, tax_rate,
                         tax_district, year_built, building_sqft, source_id, created_by, updated_by)
VALUES ('49035', '15134280190000', '15134280190000', 2026, 351800, 193490, 0.009611, '01V', 1952, 1200,
        (SELECT id FROM core.source WHERE slug = 'legacy-redfin'), 'connector:test', 'connector:test');

-- 5. Constraints.
SELECT pg_temp.pc1_expect_error($q$
  INSERT INTO core.parcel (county_fips, apn_raw, apn_norm, source_id, created_by, updated_by)
  VALUES ('16001', 'r0044300030', 'r0044300030', (SELECT id FROM core.source WHERE slug = 'legacy-redfin'), 'x', 'x')
$q$, 'core.parcel refuses an apn_norm with lowercase letters');

SELECT pg_temp.pc1_expect_error($q$
  INSERT INTO core.parcel (county_fips, apn_raw, apn_norm, tax_year, source_id, created_by, updated_by)
  VALUES ('49035', '15-13-428-019-0000', '15134280190000', 2026,
          (SELECT id FROM core.source WHERE slug = 'legacy-redfin'), 'x', 'x')
$q$, 'core.parcel refuses a second row for one parcel and tax year');

INSERT INTO core.parcel (county_fips, apn_raw, apn_norm, source_id, created_by, updated_by)
VALUES ('49049', '421231420', '421231420', (SELECT id FROM core.source WHERE slug = 'legacy-redfin'), 'x', 'x');
SELECT pg_temp.pc1_expect_error($q$
  INSERT INTO core.parcel (county_fips, apn_raw, apn_norm, source_id, created_by, updated_by)
  VALUES ('49049', '42-123-1420', '421231420', (SELECT id FROM core.source WHERE slug = 'legacy-redfin'), 'x', 'x')
$q$, 'core.parcel refuses a second row for one parcel with no tax year');

SELECT pg_temp.pc1_expect_error($q$
  INSERT INTO core.parcel (county_fips, apn_raw, apn_norm, source_id, created_by, updated_by)
  VALUES ('49011', '1', '1', (SELECT id FROM core.source WHERE slug = 'legacy-redfin'), 'x', 'x')
$q$, 'core.parcel refuses a county outside the areas (Davis County)');

SELECT pg_temp.pc1_expect_error($q$
  INSERT INTO core.listing_context (listing_id, parcel_id, parcel_match)
  VALUES ((SELECT id FROM core.listing WHERE address_line = '1 pc1 test st'),
          (SELECT id FROM core.parcel WHERE apn_norm = '15134280190000'), 'none')
$q$, 'core.listing_context refuses parcel_match none with a parcel id');

SELECT pg_temp.pc1_expect_error($q$
  INSERT INTO core.listing_context (listing_id, parcel_match) VALUES
    ((SELECT id FROM core.listing WHERE address_line = '1 pc1 test st'), 'nearby')
$q$, 'core.listing_context refuses an unknown match method');

INSERT INTO core.listing_context (listing_id, parcel_id, parcel_match, flood_zone)
VALUES ((SELECT id FROM core.listing WHERE address_line = '1 pc1 test st'),
        (SELECT id FROM core.parcel WHERE apn_norm = '15134280190000'), 'apn', 'X');

SELECT pg_temp.pc1_expect_error($q$
  INSERT INTO core.insurance_estimate (listing_id, method_version, ho3_low, ho3_mid, ho3_high)
  VALUES ((SELECT id FROM core.listing WHERE address_line = '1 pc1 test st'), '2026.1', 1500, 1400, 3000)
$q$, 'core.insurance_estimate refuses a low value above the mid value');

SELECT pg_temp.pc1_expect_error($q$
  INSERT INTO core.insurance_estimate (listing_id, method_version, ho3_low, ho3_mid, ho3_high, calibrated)
  VALUES ((SELECT id FROM core.listing WHERE address_line = '1 pc1 test st'), '2026.1', 956, 1410, 2652, true)
$q$, 'core.insurance_estimate refuses calibrated with no k_area');

SELECT pg_temp.pc1_expect_error($q$
  INSERT INTO core.insurance_estimate (listing_id, method_version, flood_low, flood_high)
  VALUES ((SELECT id FROM core.listing WHERE address_line = '1 pc1 test st'), '2026.1', 507, 1088)
$q$, 'core.insurance_estimate refuses a flood line with no flood source');

INSERT INTO core.insurance_estimate (listing_id, method_version, ho3_low, ho3_mid, ho3_high, flood_low, flood_high,
                                     flood_source, redfin_estimate, inputs)
VALUES ((SELECT id FROM core.listing WHERE address_line = '1 pc1 test st'), '2026.1', 956, 1410, 2652, 507, 1088,
        'floodinfo', 1039, '{"C": 450000}');

SELECT pg_temp.pc1_expect_error($q$
  INSERT INTO core.insurance_quote (listing_id, carrier, quoted_on, line, premium, created_by, updated_by)
  VALUES ((SELECT id FROM core.listing WHERE address_line = '1 pc1 test st'), 'Test', DATE '2026-12-01', 'ho3',
          1200, 'user:1', 'user:1')
$q$, 'core.insurance_quote refuses an HO-3 quote with no dwelling limit');

SELECT pg_temp.pc1_expect_error($q$
  INSERT INTO ref.tax_rule (state, year, exemption_percent, source_url, loaded_by)
  VALUES ('ID', 2030, 0.5, 'https://tax.idaho.gov/', 'x')
$q$, 'ref.tax_rule refuses an Idaho rule with no cap');

SELECT pg_temp.pc1_expect_error($q$
  INSERT INTO ref.tax_rate (state, county_fips, year, district_code, district_code_raw, rate, source_url, loaded_by)
  VALUES ('ID', '16001', 2026, '01-6', '01-6  ', 1.2, 'https://tax.idaho.gov/', 'x')
$q$, 'ref.tax_rate refuses a percent value as a rate');

-- 6. Grants.
SET LOCAL ROLE scout_readonly;
SELECT count(*) FROM ref.insurance_band, ref.tax_rule;
SELECT count(*) FROM core.parcel, core.listing_context, core.insurance_estimate, core.tax_history;
RESET ROLE;
SELECT pg_temp.pc1_expect_error('SET LOCAL ROLE scout_readonly; SELECT count(*) FROM core.insurance_quote',
                                'scout_readonly cannot read core.insurance_quote');
RESET ROLE;

SET LOCAL ROLE scout_app;
INSERT INTO core.insurance_quote (listing_id, carrier, quoted_on, line, dwelling_limit, deductible, premium,
                                  created_by, updated_by)
VALUES ((SELECT id FROM core.listing WHERE address_line = '1 pc1 test st'), 'Test carrier', DATE '2026-12-01',
        'ho3', 450000, 1000, 1200, 'user:1', 'user:1');
RESET ROLE;
SELECT pg_temp.pc1_expect_error(
  $q$SET LOCAL ROLE scout_app; INSERT INTO ref.tax_rate (state, county_fips, year, district_code,
     district_code_raw, rate, source_url, loaded_by) VALUES ('UT', '49049', 2026, 'X1', 'X1', 0.01, 'https://x', 'x')$q$,
  'scout_app cannot write ref.tax_rate');
RESET ROLE;
SELECT pg_temp.pc1_expect_error(
  $q$SET LOCAL ROLE scout_explorer; UPDATE ref.insurance_param SET value = 1 WHERE key = 'k_region'$q$,
  'scout_explorer cannot change ref.insurance_param');
RESET ROLE;

SET LOCAL ROLE scout_worker;
INSERT INTO ref.tax_rate (state, county_fips, year, district_code, district_code_raw, rate, source_url, loaded_by)
VALUES ('ID', '16001', 2026, '01-6', '01-6  ', 0.0091, 'https://tax.idaho.gov/', 'connector:test');
SELECT count(*) FROM core.insurance_quote;
RESET ROLE;
SELECT pg_temp.pc1_expect_error(
  $q$SET LOCAL ROLE scout_worker; DELETE FROM core.insurance_quote$q$,
  'scout_worker cannot delete a quote');
RESET ROLE;

-- 7. The check value of design 5.4 holds on the seeded rule: 351,800 x 0.55 x 0.009611 = 1,860 USD (within 1).
DO $$
DECLARE
  tax numeric;
BEGIN
  SELECT p.market_value * r.residential_taxable_share * p.tax_rate INTO tax
    FROM core.parcel p JOIN ref.tax_rule r ON r.state = 'UT' AND r.year = 2026
   WHERE p.apn_norm = '15134280190000';
  IF abs(tax - 1860) > 1 THEN
    RAISE EXCEPTION 'Check failed: the Utah tax check value is %, not 1,860.', tax;
  END IF;
END $$;

-- 8. The seed upsert sets loaded_at on a changed row only (the stale query of PC-7 reads loaded_at).
-- The statement below is a copy of the generated statement for the row k_region.
-- The test test_the_database_check_runs_the_generated_statement keeps the copy equal to the generator.
CREATE FUNCTION pg_temp.pc1_k_region_upsert() RETURNS void LANGUAGE sql AS $q$
INSERT INTO ref.insurance_param AS t (version, key, value, unit, basis, source_url, note) VALUES
  ('2026.1', 'k_region', 1.0, 'factor', 'design_value', NULL, 'Regional factor of the ICC cost. 1.0 at the start.')
ON CONFLICT (version, key) DO UPDATE SET
  value = EXCLUDED.value,
  unit = EXCLUDED.unit,
  basis = EXCLUDED.basis,
  source_url = EXCLUDED.source_url,
  note = EXCLUDED.note,
  loaded_at = now()
WHERE (t.value, t.unit, t.basis, t.source_url, t.note)
  IS DISTINCT FROM (EXCLUDED.value, EXCLUDED.unit, EXCLUDED.basis, EXCLUDED.source_url, EXCLUDED.note);
$q$;

DO $$
DECLARE
  old_time CONSTANT timestamptz := TIMESTAMPTZ '2000-01-01 00:00:00+00';
  v numeric;
  t timestamptz;
BEGIN
  UPDATE ref.insurance_param SET loaded_at = old_time WHERE version = '2026.1' AND key = 'k_region';
  -- A load with no change writes nothing.
  PERFORM pg_temp.pc1_k_region_upsert();
  SELECT loaded_at INTO t FROM ref.insurance_param WHERE version = '2026.1' AND key = 'k_region';
  IF t IS DISTINCT FROM old_time THEN
    RAISE EXCEPTION 'Check failed: a seed load with no change wrote loaded_at (%).', t;
  END IF;
  -- A load after a value change writes the seed value and a new load time.
  UPDATE ref.insurance_param SET value = value + 0.25 WHERE version = '2026.1' AND key = 'k_region';
  PERFORM pg_temp.pc1_k_region_upsert();
  SELECT value, loaded_at INTO v, t FROM ref.insurance_param WHERE version = '2026.1' AND key = 'k_region';
  IF v <> 1.0 THEN
    RAISE EXCEPTION 'Check failed: the seed load did not put back the value of k_region (%).', v;
  END IF;
  IF t IS NULL OR t <= old_time THEN
    RAISE EXCEPTION 'Check failed: the seed load changed a row and loaded_at is not newer (%).', t;
  END IF;
END $$;

ROLLBACK;

\echo PC-1 database checks passed.
