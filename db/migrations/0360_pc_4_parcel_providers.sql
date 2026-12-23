-- migrate:up
-- Work package PC-4. Egress provider rows and data sources of the four parcel layers
-- (subsystem-property-context.md sections 5.1 and 7, subsystem-area-intel.md section 8.1).
--
-- This file creates no table. It does these steps:
-- 1. It adds one jobs.provider row for each parcel host, with class open_data, a gap of 2 s,
--    the daily request budget of subsystem-property-context.md section 7 and a path-prefix list.
--    The services1 and services2 rows also hold the organization prefixes of subsystem-area-intel.md 8.1.
--    A request to an other path on these hosts is refused before DNS (scout/scout/egress/http.py, check 7).
-- 2. It adds one core.source row for each parcel layer owner. The slugs are the slugs of
--    subsystem-area-intel.md section 6.1 (slco-gis, slc-gis, ugrc, ada-gis).
-- Each provider stays off after install. The owner enables it (scout/ops/runbooks/parcels.md).
SET LOCAL ROLE scout_owner;

INSERT INTO jobs.provider (key, name, egress_class, hosts, path_prefixes, min_gap_ms, daily_request_budget)
VALUES
  ('slco-gis', 'Salt Lake County GIS (parcel values, tax rate)', 'open_data',
   ARRAY['apps.saltlakecounty.gov'], ARRAY['/slcogis/rest/services/'], 2000, 3000),
  ('slc-gis', 'Salt Lake City GIS (parcel zoning and flags)', 'open_data',
   ARRAY['maps.slc.gov'], ARRAY['/server/rest/services/'], 2000, 2000),
  ('arcgis-services1', 'ArcGIS Online services1 (UGRC SGID, MAG, Boise)', 'open_data',
   ARRAY['services1.arcgis.com'], ARRAY['/99lidPhWCzftIe9K/', '/WHM6qC35aMtyAAlN/', '/taguadKoI1XFwivx/'],
   2000, 2000),
  ('arcgis-services2', 'ArcGIS Online services2 (Ada County, ACHD)', 'open_data',
   ARRAY['services2.arcgis.com'], ARRAY['/dgGjZc6xAH5m5JyP/', '/nAPVXppTJAHM40Se/'], 2000, 3000)
ON CONFLICT (key) DO NOTHING;

INSERT INTO core.source (slug, name, kind, provider_key, licence, attribution, terms_url, trust_rank)
VALUES
  ('slco-gis', 'Salt Lake County Assessor parcel layer', 'api', 'slco-gis',
   'Assessor disclaimer: information only, no resale, no sublicense, no commercial reproduction.',
   'Salt Lake County Assessor', 'https://apps.saltlakecounty.gov/assessor/new/disclaimer.html', 40),
  ('slc-gis', 'Salt Lake City parcel layer', 'api', 'slc-gis',
   'No licence text found. Personal use only.', 'Salt Lake City', NULL, 45),
  ('ugrc', 'UGRC SGID parcels (LIR)', 'api', 'arcgis-services1',
   'CC BY 4.0', 'UGRC SGID', NULL, 45),
  ('ada-gis', 'Ada County Assessor parcel layer', 'api', 'arcgis-services2',
   'Item licence CC0. Assessor page: do not re-distribute this record.', 'Ada County Assessor', NULL, 40)
ON CONFLICT (slug) DO NOTHING;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DELETE FROM core.source s
 WHERE s.slug IN ('slco-gis', 'slc-gis', 'ugrc', 'ada-gis')
   AND NOT EXISTS (SELECT 1 FROM raw.record r WHERE r.source_id = s.id)
   AND NOT EXISTS (SELECT 1 FROM jobs.run r WHERE r.source_id = s.id)
   AND NOT EXISTS (SELECT 1 FROM core.parcel p WHERE p.source_id = s.id);
DELETE FROM jobs.provider p
 WHERE p.key IN ('slco-gis', 'slc-gis', 'arcgis-services1', 'arcgis-services2')
   AND NOT EXISTS (SELECT 1 FROM jobs.request_log l WHERE l.provider_key = p.key)
   AND NOT EXISTS (SELECT 1 FROM core.source s WHERE s.provider_key = p.key);
RESET ROLE;
