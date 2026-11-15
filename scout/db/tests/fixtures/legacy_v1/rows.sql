-- Test fixture of work package P0-05: rows for the old Scout tables (v1).
-- All values are synthetic. No value comes from the live database. The portal URLs are text only.
-- The test never sends a request to them.
--
-- The listings table gets exactly 13,132 rows, like the live table (PLAN.md section 12.3):
-- 18 hand-made rows with known results (tests in p0_05_legacy_import_test.sh) and generated rows.

-- Points.
CREATE TEMP TABLE pt (name text PRIMARY KEY, g geography);
INSERT INTO pt VALUES
  ('boise',     ST_SetSRID(ST_MakePoint(-116.2023, 43.6150), 4326)::geography),
  ('meridian',  ST_SetSRID(ST_MakePoint(-116.3915, 43.6121), 4326)::geography),
  ('caldwell',  ST_SetSRID(ST_MakePoint(-116.6870, 43.6629), 4326)::geography),
  ('slc',       ST_SetSRID(ST_MakePoint(-111.8910, 40.7608), 4326)::geography),
  ('foothills', ST_SetSRID(ST_MakePoint(-116.1500, 43.6200), 4326)::geography);

-- Hand-made listings. ----------------------------------------------------------------------------------
INSERT INTO listings (id, source_site, address, geom, price, beds, baths, sqft, status, thumbnail_url, details, first_seen, last_seen)
SELECT v.id, v.site, v.address, (SELECT g FROM pt WHERE name = v.p), v.price, v.beds, v.baths, v.sqft, v.status,
       v.thumb, v.details::jsonb, now() - interval '200 days', now() - interval '12 days'
FROM (VALUES
  ('redfin:1001', 'redfin', '123 W Main St, Boise, ID, 83702', 'boise', 450000, 3, 2.5::real, 1850, 'Active',
   'https://ssl.cdn-redfin.com/photo/92/bigphoto/123/1001_0.jpg',
   '{"listing_url": "https://www.redfin.com/ID/Boise/123-W-Main-St-83702/home/1001", "agent": "Pat Agent",
     "pull_area": "Boise, ID", "miss": 0,
     "facts": {"year_built": 1998, "lot_sqft": 7405, "lot_size": "7,405 sq ft", "hoa": "$45/month",
               "list_date": "2026-09-01", "property_type": "Single Family Residential", "days_on_redfin": 60},
     "photos": ["https://ssl.cdn-redfin.com/photo/92/bigphoto/123/1001_1.jpg", "https://photos.zillowstatic.com/fp/a1.jpg"]}'),
  ('redfin:1002', 'redfin', '200 N 8th St, Boise, ID 83702', 'boise', NULL, 2, 1, 900, 'Active',
   'https://photos.zillowstatic.com/fp/b2-p_e.jpg',
   '{"listing_url": "https://www.redfin.com/ID/Boise/200-N-8th-St-83702/home/1002",
     "photos": ["https://photos.zillowstatic.com/fp/b2-1.jpg", "//photos.zillowstatic.com/fp/b2-2.webp"],
     "note": "See https://photos.zillowstatic.com/fp/b2-3.jpg for the view"}'),
  ('redfin:1003', 'redfin', '300 E Park Blvd, Boise, ID 83712', 'boise', 0, 4, 3, 2400, 'Coming soon', NULL, '{}'),
  ('redfin:1004', 'redfin', '400 S Capitol Blvd, Boise, ID 83702', 'boise', 225000, 1, 1, 650, 'Active', NULL, '{}'),
  ('redfin:1005', 'redfin', '500 W Bannock St, Boise, ID 83702', 'boise', 1200000, 5, 4, 4100, 'Pending', NULL, '{}'),
  ('redfin:1006', 'redfin', '600 W Idaho St, Boise, ID 83702', 'boise', 224999, 1, 1, 600, 'Active', NULL, '{}'),
  ('redfin:1007', 'redfin', '700 W Jefferson St, Boise, ID 83702', 'boise', 1200001, 6, 5, 5200, 'Active', NULL, '{}'),
  ('redfin:1008', 'redfin', '800 Cleveland Blvd, Caldwell, ID 83605', 'caldwell', 400000, 3, 2, 1600, 'Active',
   'https://ssl.cdn-redfin.com/photo/92/bigphoto/800/1008_0.jpg', '{}'),
  ('redfin:1009', 'redfin', '900 W State St, Boise, ID 83702', NULL, 500000, 3, 2, 1700, 'Active', NULL, '{}'),
  ('redfin:abc',  'redfin', '1000 W Fort St, Boise, ID 83702', 'boise', 500000, 3, 2, 1700, 'Active', NULL, '{}'),
  ('redfin:1010', 'redfin', NULL, 'boise', 500000, 3, 2, 1700, 'Active', NULL, '{}'),
  ('zillow:2001', 'zillow', '1100 W Hays St, Boise, ID 83702', 'boise', 500000, 3, 2, 1500, 'FOR_SALE',
   'https://photos.zillowstatic.com/fp/z2001-p_e.jpg', '{"listing_url": "https://www.zillow.com/homedetails/2001_zpid/"}'),
  ('redfin:1011', 'redfin', '1200 W Franklin St, Boise, ID 83702', 'boise', 650000, 99, -1::real, -5, 'Active', NULL,
   '{"facts": {"year_built": "unknown", "hoa": "call agent", "list_date": "2026-13-45", "lot_sqft": "big",
               "property_type": "Condo/Co-op"}}'),
  ('redfin:1012', 'redfin', '456 Oak Ave #12, Meridian, ID, 83642', 'meridian', 380000, 2, 2, 1100, 'Active', NULL,
   '{"facts": {"property_type": "Townhouse", "hoa": "$1,200/year"}}'),
  ('redfin:1013', 'redfin', '1300 W Washington St, Boise, ID 83702', 'boise', 700000, 3, 2, 1900, 'Active',
   'http://ssl.cdn-redfin.com/photo/92/bigphoto/130/1013_0.jpg', '{}'),
  ('redfin:1014', 'redfin', '50 S Main St, Salt Lake City, UT 84101', 'slc', 500000, 2, 2, 1200, 'Active', NULL, '{}'),
  ('redfin:1015', 'redfin', '1500 W Grove St, Boise, ID 83702', 'boise', 520000, 3, 2, 1600, 'Active',
   'https://ap.rdcpix.com/abc/1015.jpg', '{"facts": {"hoa": "$300 quarterly"}}'),
  ('unknown:1',   'trulia', '1600 W Main St, Boise, ID 83702', 'boise', 500000, 3, 2, 1700, 'Active', NULL, '{}')
) AS v(id, site, address, p, price, beds, baths, sqft, status, thumb, details);

-- Generated listings up to 13,132 rows. --------------------------------------------------------------
-- Every third row is in Canyon County (archived). Prices cycle through null, out of band, in band and 0.
INSERT INTO listings (id, source_site, address, geom, price, beds, baths, sqft, status, thumbnail_url, details, first_seen, last_seen)
SELECT CASE WHEN i % 130 = 0 THEN 'zillow:' || (900000 + i) ELSE 'redfin:' || (100000 + i) END,
       CASE WHEN i % 130 = 0 THEN 'zillow' ELSE 'redfin' END,
       -- Redfin rows use the old scraper form "street, city, ST, zip". Zillow rows use "street, city, ST zip".
       i || ' N Test St, ' || CASE WHEN i % 3 = 0 THEN 'Caldwell, ID' ELSE 'Boise, ID' END
         || CASE WHEN i % 130 = 0 THEN ' ' ELSE ', ' END
         || CASE WHEN i % 3 = 0 THEN '83605' ELSE '83702' END,
       CASE WHEN i % 3 = 0
            THEN ST_SetSRID(ST_MakePoint(-116.72 + (i % 41) * 0.001, 43.64 + (i % 37) * 0.001), 4326)::geography
            ELSE ST_SetSRID(ST_MakePoint(-116.35 + (i % 101) * 0.002, 43.56 + (i % 53) * 0.0019), 4326)::geography END,
       (ARRAY[NULL, 150000, 300000, 600000, 950000, 1500000, 0])[1 + i % 7],
       1 + i % 5, (1 + i % 4)::real, 800 + (i % 30) * 100,
       (ARRAY['Active', 'active', 'Pending', 'Coming Soon'])[1 + i % 4],
       (ARRAY['https://ssl.cdn-redfin.com/photo/92/bigphoto/' || i || '/x_0.jpg',
              'https://photos.zillowstatic.com/fp/' || i || '-p_e.jpg',
              NULL,
              'https://ap.rdcpix.com/' || i || '/photo.jpg'])[1 + i % 4],
       jsonb_build_object(
         'listing_url', 'https://www.redfin.com/ID/Boise/' || i || '-N-Test-St-83702/home/' || (100000 + i),
         'pull_area', 'Boise, ID', 'miss', 0,
         'facts', jsonb_build_object('year_built', 1950 + i % 70, 'list_date', to_char(current_date - (i % 200), 'YYYY-MM-DD')),
         'photos', CASE WHEN i % 5 = 0 THEN jsonb_build_array('https://photos.zillowstatic.com/fp/' || i || '-1.jpg') END),
       now() - interval '300 days', now() - interval '12 days'
  FROM generate_series(1, (13132 - (SELECT count(*) FROM listings))::int) AS i;

-- Snapshots. -------------------------------------------------------------------------------------------
-- redfin:1001: listed, same, price change, status change, price and status change. That gives 5 events.
INSERT INTO listing_snapshots (listing_id, price, status, observed_at) VALUES
  ('redfin:1001', 450000, 'Active',  now() - interval '50 days'),
  ('redfin:1001', 450000, 'Active',  now() - interval '40 days'),
  ('redfin:1001', 440000, 'Active',  now() - interval '30 days'),
  ('redfin:1001', 440000, 'Pending', now() - interval '20 days'),
  ('redfin:1001', 430000, 'Sold',    now() - interval '15 days'),
  ('redfin:1008', 400000, 'Active',  now() - interval '30 days'),
  ('redfin:1008', 390000, 'Active',  now() - interval '20 days');

-- Four snapshots for each generated listing: listed, same, price change, status change.
INSERT INTO listing_snapshots (listing_id, price, status, observed_at)
SELECT l.id,
       CASE WHEN k >= 3 AND l.price > 5000 THEN l.price - 5000 ELSE l.price END,
       CASE WHEN k = 4 THEN 'Pending' ELSE 'Active' END,
       now() - (50 - k * 10) * interval '1 day'
  FROM listings l CROSS JOIN generate_series(1, 4) AS k
 WHERE l.id ~ '^(redfin|zillow):[0-9]{6,}$';

-- Campgrounds. -----------------------------------------------------------------------------------------
INSERT INTO campgrounds (id, provider, name, geom, meta) VALUES
  ('osm:node/1', 'osm', 'Park City Camp', ST_SetSRID(ST_MakePoint(-111.50, 40.65), 4326)::geography,
   '{"operator": "State", "website": "https://example.org/camp", "addr:city": "Park City", "city": "Park City", "state": "UT", "geo_checked": true}'),
  ('232', 'recreation_gov', 'Moab Camp', ST_SetSRID(ST_MakePoint(-109.55, 38.57), 4326)::geography,
   '{"preview_image_url": "https://cdn.recreation.gov/public/images/232.jpg"}'),
  ('osm:node/3', 'osm', 'Bear Lake Idaho Camp', ST_SetSRID(ST_MakePoint(-111.33, 42.15), 4326)::geography, '{}'),
  ('osm:node/4', 'osm', 'Evanston Camp', ST_SetSRID(ST_MakePoint(-110.96, 41.27), 4326)::geography, '{}'),
  ('idaho:lucky-peak', 'idaho', 'Foothills Camp', (SELECT g FROM pt WHERE name = 'foothills'),
   '{"preview_image_url": "https://photos.zillowstatic.com/fp/camp.jpg"}'),
  ('osm:node/6', 'osm', 'McCall Camp', ST_SetSRID(ST_MakePoint(-116.10, 44.91), 4326)::geography, '{}'),
  ('osm:node/7', 'osm', NULL, ST_SetSRID(ST_MakePoint(-111.85, 40.20), 4326)::geography, '{"tourism": "camp_site"}'),
  ('osm:node/8', 'osm', 'No Point Camp', NULL, '{}');

-- Events. ----------------------------------------------------------------------------------------------
INSERT INTO events (id, source, title, category, geom, starts_at, ends_at, meta, venue, url, area, image) VALUES
  ('evt:a', 'jsonld', 'Future concert', 'Concert', (SELECT g FROM pt WHERE name = 'boise'),
   now() + interval '10 days', now() + interval '10 days 3 hours', '{"description": "Music in the park"}', 'Park', 'https://example.org/a', 'Boise', 'https://example.org/a.jpg'),
  ('evt:b', 'jsonld', 'Past fair', 'Fair', (SELECT g FROM pt WHERE name = 'boise'),
   now() - interval '10 days', now() - interval '9 days', '{}', NULL, 'https://example.org/b', 'Boise', NULL),
  ('evt:c', 'jsonld', 'Running market', 'Market', (SELECT g FROM pt WHERE name = 'boise'),
   now() - interval '2 days', now() + interval '2 days', '{}', NULL, 'https://example.org/c', 'Boise', NULL),
  ('evt:d', 'jsonld', 'Caldwell rodeo', 'Sports', (SELECT g FROM pt WHERE name = 'caldwell'),
   now() + interval '5 days', NULL, '{}', NULL, 'https://example.org/d', 'Caldwell', NULL),
  ('evt:e', 'jsonld', 'No point event', 'Other', NULL,
   now() + interval '5 days', NULL, '{}', NULL, 'https://example.org/e', 'Boise', NULL),
  ('evt:f', 'jsonld', 'Image event', 'Theater', (SELECT g FROM pt WHERE name = 'meridian'),
   now() + interval '5 days', NULL, '{}', NULL, 'https://example.org/f', 'Meridian', 'https://photos.zillowstatic.com/fp/evt.jpg'),
  ('evt:g', 'jsonld', 'No start event', 'Other', (SELECT g FROM pt WHERE name = 'boise'),
   NULL, now() + interval '5 days', '{}', NULL, 'https://example.org/g', 'Boise', NULL),
  ('evt:h', 'jsonld', 'Bad end event', 'Family', (SELECT g FROM pt WHERE name = 'boise'),
   now() + interval '6 days', now() + interval '5 days', '{}', NULL, 'not a url', 'Boise', NULL);

-- Locations and news. -------------------------------------------------------------------------------
INSERT INTO locations (id, label, lat, lng) VALUES
  (1, 'Boise, ID', 43.6150, -116.2023),
  (2, 'Meridian, ID', 43.6121, -116.3915),
  (3, 'Caldwell, ID', 43.6629, -116.6870);
SELECT setval('locations_id_seq', 3);

INSERT INTO news_items (id, url, url_key, title, source, summary, location_id, published, created_at, image_url, category) VALUES
  (1, 'https://news.example.org/1', 'k1', 'Boise news', 'Paper', 'Summary', 1, now() - interval '5 days', now() - interval '5 days', 'https://news.example.org/1.jpg', 'community'),
  (2, 'https://news.example.org/2', 'k2', 'Old Boise news', 'Paper', NULL, 1, now() - interval '100 days', now() - interval '100 days', NULL, NULL),
  (3, 'https://news.example.org/3', 'k3', 'Caldwell news', 'Paper', NULL, 3, now() - interval '5 days', now() - interval '5 days', NULL, NULL),
  (4, 'https://news.example.org/4', 'k4', 'No location news', 'Paper', NULL, NULL, now() - interval '5 days', now() - interval '5 days', NULL, NULL),
  (5, 'https://news.example.org/5', 'k5', 'Meridian news', 'Paper', NULL, 2, NULL, now() - interval '1 day', NULL, NULL),
  (6, 'ftp://news.example.org/6', 'k6', 'Bad URL news', 'Paper', NULL, 1, now() - interval '5 days', now() - interval '5 days', NULL, NULL),
  (7, 'https://news.example.org/7', 'k7', 'Image news', 'Paper', NULL, 1, now() - interval '3 days', now() - interval '3 days', 'https://photos.zillowstatic.com/fp/news.jpg', NULL),
  (8, 'https://news.example.org/1', 'k8', 'Duplicate Boise news', 'Paper', NULL, 1, now() - interval '6 days', now() - interval '6 days', NULL, NULL);
SELECT setval('news_items_id_seq', 8);

-- Users, settings and tables that must not move. ----------------------------------------------------
INSERT INTO users (email, pw_hash, is_admin, totp_secret, totp_enabled, role) VALUES
  ('Owner.Person@Example.org', '$argon2id$v=19$m=65536,t=3,p=4$c2FsdHNhbHQ$aGFzaGhhc2hoYXNoaGFzaA', true, 'JBSWY3DPEHPK3PXP', true, 'admin'),
  ('partner@example.org', 'pbkdf2:sha256:not-argon2', false, NULL, false, 'member');

INSERT INTO app_settings (key, value) VALUES
  ('home_location', '{"lat": 43.6, "lng": -116.2}'),
  ('theme', '"dark"');

INSERT INTO secrets (name, value) VALUES ('fixture_secret', 'not-a-real-secret');
INSERT INTO api_tokens (token_hash, name) VALUES ('0000', 'fixture');
INSERT INTO itineraries (id) VALUES ('it-1');
INSERT INTO workflow_entity (id, name) VALUES ('wf-1', 'fixture');
