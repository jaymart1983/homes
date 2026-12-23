-- migrate:up
-- Work package L5. The source row of the RealtyAPI Redfin connector (subsystem-listings.md sections 4.1 and 4.7).
-- The connector scout/scout/connectors/realtyapi_redfin.py writes its raw records and candidates with this source.
-- The source slug is realtyapi-redfin. The trust rank is 50 (design section 4.7).
-- Work package L1c (0050) added the provider row realtyapi-redfin. The provider stays off after install.
-- This file adds no table.
SET LOCAL ROLE scout_owner;

INSERT INTO core.source (slug, name, kind, provider_key, attribution, trust_rank)
VALUES ('realtyapi-redfin', 'RealtyAPI, Redfin search and detail', 'api', 'realtyapi-redfin',
        'Listing data from Redfin through RealtyAPI', 50)
ON CONFLICT (slug) DO NOTHING;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
-- The delete fails when a raw record or a listing refers to the source. Then the data stays.
DELETE FROM core.source WHERE slug = 'realtyapi-redfin';
RESET ROLE;
