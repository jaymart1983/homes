-- T-A1 ledger export (AI-12a). Prints CSV with a header row. Runbook: docs/rebuild/runbooks/tests/ai12-area-intel.md
-- Set the test window with: -v from='2026-12-01 00:00-07' -v to='2026-12-03 00:00-07'
-- The host list is subsystem-area-intel.md section 8.1. Do not start a bulk import in the window.
\set ON_ERROR_STOP on
COPY (
  SELECT at, host, status_code, outcome, provider_key, run_id
    FROM jobs.request_log
   WHERE at >= :'from' AND at < :'to'
     AND host IN ('apps.saltlakecounty.gov', 'maps.slc.gov', 'services.arcgis.com', 'services1.arcgis.com',
                  'services2.arcgis.com', 'services5.arcgis.com', 'services9.arcgis.com',
                  'gis2.southjordanutah.gov', 'gis.achdidaho.org', 'gisp.itd.idaho.gov', 'swidrdc.org',
                  'www.udottraffic.utah.gov', '511.idaho.gov', 'adacountyassessor.org')
   ORDER BY at
) TO STDOUT WITH (FORMAT csv, HEADER);
