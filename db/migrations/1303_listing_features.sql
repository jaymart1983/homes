-- migrate:up
-- AiR follow-ups round 4 (owner, 2026-11-17): the facts that AiR, AiF and the cloud research need for
-- garage, parking and view questions. core.listing_detail.amenities holds them as MLS key-value lists
-- ([{group, entries: [{name, values}]}]), for example {"name": "# of Garage Spaces", "values": ["4"]}.
-- This file does these steps:
--   1. It creates core.garage_from_text(): the garage size from listing text ("3-car", "three car garage").
--   2. It creates the view core.listing_features: garage spaces (MLS data first, then the listing text),
--      parking total, lot size, year built, stories and the view entries of the amenities.
SET LOCAL ROLE scout_owner;

CREATE FUNCTION core.garage_from_text(t text) RETURNS int
LANGUAGE sql IMMUTABLE PARALLEL SAFE SET search_path = pg_catalog AS $fn$
  SELECT CASE
    WHEN t ~* '\m[1-9]\s*-?\s*car\M' THEN (regexp_match(t, '\m([1-9])\s*-?\s*car\M', 'i'))[1]::int
    WHEN t ~* '\m(one|two|three|four|five|six)\s*-?\s*car\M'
      THEN array_position(ARRAY['one', 'two', 'three', 'four', 'five', 'six'],
                          lower((regexp_match(t, '\m(one|two|three|four|five|six)\s*-?\s*car\M', 'i'))[1]))
  END
$fn$;
COMMENT ON FUNCTION core.garage_from_text(text) IS 'Garage size from listing text, for example 3 for "3-car garage" or "three car". Null when the text names none.';

CREATE VIEW core.listing_features AS
SELECT l.id AS listing_id,
       coalesce(a.garage, core.garage_from_text(d.description)) AS garage_spaces,
       CASE WHEN a.garage IS NOT NULL THEN 'mls'
            WHEN core.garage_from_text(d.description) IS NOT NULL THEN 'listing_text' END AS garage_source,
       a.parking_total,
       l.lot_sqft,
       l.year_built,
       d.stories,
       a.view_notes
  FROM core.listing l
  LEFT JOIN core.listing_detail d ON d.listing_id = l.id
  LEFT JOIN LATERAL (
    SELECT max(CASE WHEN e->>'name' ~* '^\s*(#|number)?\s*(of)?\s*garage\s*spaces?\s*$'
                    THEN least(substring(e->'values'->>0 FROM '(\d+)')::int, 20) END) AS garage,
           max(CASE WHEN e->>'name' ~* '(parking\s*total|total\s*parking|^\s*(#|number)?\s*(of)?\s*parking\s*spaces?\s*$)'
                    THEN least(substring(e->'values'->>0 FROM '(\d+)')::int, 50) END) AS parking_total,
           (array_agg(DISTINCT left(coalesce(e->>'name', '') || ': ' || translate((e->'values')::text, '[]"', ''), 160))
              FILTER (WHERE coalesce(e->>'name', '') ~* 'view'
                         OR (e->'values')::text ~* 'view|mountain'))[1:8] AS view_notes
      FROM jsonb_array_elements(CASE WHEN jsonb_typeof(d.amenities) = 'array' THEN d.amenities
                                     ELSE '[]'::jsonb END) g,
           jsonb_array_elements(CASE WHEN jsonb_typeof(g->'entries') = 'array' THEN g->'entries'
                                     ELSE '[]'::jsonb END) e
  ) a ON true;
COMMENT ON VIEW core.listing_features IS 'Garage, parking, lot, age, stories and view facts of each listing, from the MLS amenities and the listing text. Not stored.';
COMMENT ON COLUMN core.listing_features.listing_id IS 'Listing (core.listing).';
COMMENT ON COLUMN core.listing_features.garage_spaces IS 'Garage spaces: the MLS entry "# of Garage Spaces", else the listing text ("3-car garage"). Null when unknown.';
COMMENT ON COLUMN core.listing_features.garage_source IS 'Origin of garage_spaces: mls or listing_text. Null when unknown.';
COMMENT ON COLUMN core.listing_features.parking_total IS 'Total parking spaces of the MLS data. Null when unknown.';
COMMENT ON COLUMN core.listing_features.lot_sqft IS 'Lot size in square feet (core.listing.lot_sqft).';
COMMENT ON COLUMN core.listing_features.year_built IS 'Year built (core.listing.year_built).';
COMMENT ON COLUMN core.listing_features.stories IS 'Number of stories (core.listing_detail.stories).';
COMMENT ON COLUMN core.listing_features.view_notes IS 'MLS amenity entries about a view or mountains, as "name: values", 8 or fewer. Seller data.';
GRANT SELECT ON core.listing_features TO scout_app, scout_worker, scout_explorer, scout_readonly;

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
DROP VIEW core.listing_features;
DROP FUNCTION core.garage_from_text(text);
RESET ROLE;
