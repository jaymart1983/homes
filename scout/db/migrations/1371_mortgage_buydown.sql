-- migrate:up
-- Relative temporary buydowns (owner feedback on app-test, 2026-11-18). This file creates no table.
--
-- 1. core.mortgage_offer gets a kind: fixed (a note rate) or relative_buydown (yearly steps in points below the
--    market estimate of the listing, for example {2,1}: year 1 base - 2, year 2 base - 1, then the base).
--    A relative offer has no note rate.
-- 2. core.listing_incentive: the kind temporary_buydown becomes relative_buydown (schedule "2-1" = steps
--    below the base rate). New optional columns points and fees_usd of a buydown offer.
--    An absolute "rates as low as 3.49%" stays advertised_rate (a teaser rate).
SET LOCAL ROLE scout_owner;

ALTER TABLE core.mortgage_offer
  ADD COLUMN kind text NOT NULL DEFAULT 'fixed' CHECK (kind IN ('fixed', 'relative_buydown')),
  ADD COLUMN steps numeric(4,2)[] NOT NULL DEFAULT '{}'
    CHECK (cardinality(steps) <= 3 AND 0 <= ALL (steps) AND 5 >= ALL (steps)),
  ALTER COLUMN rate_pct DROP NOT NULL,
  ADD CONSTRAINT mortgage_offer_kind_terms CHECK (
    (kind = 'fixed' AND rate_pct IS NOT NULL) OR (kind = 'relative_buydown' AND cardinality(steps) BETWEEN 1 AND 3));
COMMENT ON COLUMN core.mortgage_offer.kind IS 'fixed: a note rate. relative_buydown: steps in points below the market estimate, then the market estimate.';
COMMENT ON COLUMN core.mortgage_offer.steps IS 'Points below the base rate in year 1, 2 and 3 of a relative buydown, for example {2,1}. Empty for fixed.';
COMMENT ON COLUMN core.mortgage_offer.rate_pct IS 'Note rate in percent of a fixed offer. Null for a relative buydown.';

-- Drop each check of core.listing_incentive that names the old kind. Postgres named them.
DO $$
DECLARE
  c record;
BEGIN
  FOR c IN
    SELECT conname FROM pg_constraint
     WHERE conrelid = 'core.listing_incentive'::regclass AND contype = 'c'
       AND pg_get_constraintdef(oid) LIKE '%temporary_buydown%'
  LOOP
    EXECUTE format('ALTER TABLE core.listing_incentive DROP CONSTRAINT %I', c.conname);
  END LOOP;
END $$;

UPDATE core.listing_incentive SET kind = 'relative_buydown' WHERE kind = 'temporary_buydown';

ALTER TABLE core.listing_incentive
  ADD CONSTRAINT listing_incentive_kind_check CHECK (kind IN ('relative_buydown', 'permanent_buydown',
                                                              'seller_credit', 'advertised_rate', 'other')),
  ADD CONSTRAINT listing_incentive_relative_schedule CHECK (kind <> 'relative_buydown' OR schedule IS NOT NULL),
  ADD COLUMN points numeric(5,3) CHECK (points > 0 AND points <= 5),
  ADD COLUMN fees_usd numeric(10,2) CHECK (fees_usd > 0);
COMMENT ON COLUMN core.listing_incentive.kind IS 'relative_buydown (for example 2-1: points below the base rate in year 1 and 2), permanent_buydown, seller_credit, advertised_rate (an absolute teaser rate, "rates as low as") or other.';
COMMENT ON COLUMN core.listing_incentive.schedule IS 'Steps of a relative buydown in points below the base rate by year, for example 2-1, 1-0 or 3-2-1.';
COMMENT ON COLUMN core.listing_incentive.points IS 'Points that the buyer pays for the incentive. Null: none given.';
COMMENT ON COLUMN core.listing_incentive.fees_usd IS 'Fees of the incentive in USD. Null: none given.';

RESET ROLE;

-- migrate:down
SET LOCAL ROLE scout_owner;
ALTER TABLE core.listing_incentive
  DROP CONSTRAINT listing_incentive_kind_check,
  DROP CONSTRAINT listing_incentive_relative_schedule,
  DROP COLUMN points,
  DROP COLUMN fees_usd;
UPDATE core.listing_incentive SET kind = 'temporary_buydown' WHERE kind = 'relative_buydown';
ALTER TABLE core.listing_incentive
  ADD CONSTRAINT listing_incentive_kind_check CHECK (kind IN ('temporary_buydown', 'permanent_buydown',
                                                              'seller_credit', 'advertised_rate', 'other')),
  ADD CONSTRAINT listing_incentive_check CHECK (kind <> 'temporary_buydown' OR schedule IS NOT NULL);
DELETE FROM core.mortgage_offer WHERE kind = 'relative_buydown';
ALTER TABLE core.mortgage_offer
  DROP CONSTRAINT mortgage_offer_kind_terms,
  DROP COLUMN kind,
  DROP COLUMN steps,
  ALTER COLUMN rate_pct SET NOT NULL;
RESET ROLE;
