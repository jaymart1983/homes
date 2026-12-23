-- migrate:up
-- Work package L9. The source row of the RealtyAPI Redfin detail job (subsystem-listings.md sections 4.5,
-- 4.6 rule 4, 4.7 and 6.3, PLAN.md section 5 rule 3).
-- The detail job scout/scout/connectors/realtyapi_redfin_detail.py writes its raw records
-- (external_id redfin:<propertyId>:detail), its core.listing_detail rows and its history events with this source.
-- A separate source keeps the detail raw records out of a reprocess run of the search connector.
-- The search connector and the detail job use the same provider row realtyapi-redfin, so one budget applies.
-- The trust rank is 50, the same rank as the search source (design section 4.7).
-- This file adds no table.
SET LOCAL ROLE scout_owner;

INSERT INTO core.source (slug, name, kind, provider_key, attribution, trust_rank)
VALUES ('realtyapi-redfin-detail', 'RealtyAPI, Redfin detail data', 'api', 'realtyapi-redfin',
        'Listing detail data from Redfin through RealtyAPI', 50)
ON CONFLICT (slug) DO NOTHING;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
-- The delete fails when a raw record, a detail row or an event refers to the source. Then the data stays.
DELETE FROM core.source WHERE slug = 'realtyapi-redfin-detail';
RESET ROLE;
